import codecs
import contextlib
import functools
import io
import os
import re
import sys
import tempfile
import types
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

try:
    from StringIO import StringIO
except ImportError:
    from io import StringIO

try:
    import curses
except ImportError:
    curses = None

import cantools
import cantools.database
from cantools.database.can.c_source import camel_to_snake_case, generate
from cantools.subparsers.__utils__ import format_container_message
from cantools.subparsers.dump import _dump_can_message


def with_fake_screen_width(screen_width):
    def decorator(test_method):
        @functools.wraps(test_method)
        def wrapper(*args, **kwargs):
            default_curses = None

            if curses is not None:
                default_curses = curses
                curses_mock_name = 'curses_mock'
                curses_mock = types.ModuleType(curses_mock_name)
                sys.modules['curses'] = curses_mock
                curses_mock.initscr = lambda: types.SimpleNamespace(getmaxyx=lambda: (0, screen_width))
                curses_mock.endwin = lambda: None

            test_method_return = test_method(*args, **kwargs)

            if default_curses is not None:
                sys.modules['curses'] = default_curses

            # A test method doesn't return anything, but return anyway to be
            # completely transparent.
            return test_method_return
        return wrapper
    return decorator


def _strip_c_comments(code):
    """Replace C comments with whitespace, respecting string/char literals."""
    result = []
    index = 0
    length = len(code)

    while index < length:
        char = code[index]

        if char in ('"', "'"):
            quote = char
            result.append(char)
            index += 1

            while index < length:
                char = code[index]
                result.append(char)
                index += 1

                if char == '\\' and index < length:
                    result.append(code[index])
                    index += 1
                elif char == quote:
                    break
        elif code.startswith('/*', index):
            result.append(' ')
            index += 2

            while index < length and not code.startswith('*/', index):
                if code[index] == '\n':
                    result.append('\n')
                else:
                    result.append(' ')
                index += 1

            if index < length:
                index += 2
        elif code.startswith('//', index):
            result.append(' ')
            index += 2

            while index < length and code[index] != '\n':
                result.append(' ')
                index += 1
        else:
            result.append(char)
            index += 1

    return ''.join(result)


def _compact_c(code):
    return re.sub(r'\s+', ' ', _strip_c_comments(code)).strip()


def _normalize_c_signature(return_type, name, parameters):
    return_type = re.sub(r'\s+', ' ', return_type).strip()
    parameters = re.sub(r'\s+', ' ', parameters).strip()
    parameters = re.sub(r'\s*\*\s*', '*', parameters)
    parameters = re.sub(r'\s*,\s*', ', ', parameters)
    return f'{return_type} {name}({parameters})'


def _c_function_pattern(terminator):
    return re.compile(
        r'^[ \t]*([A-Za-z_][\w \t\*]*?)\s*\b([A-Za-z_]\w*)\s*\(([^)]*)\)\s*'
        + re.escape(terminator),
        re.MULTILINE)


def _parse_c_functions(code, terminator):
    """Map function names to normalized signatures in a C file."""
    return {
        match.group(2): _normalize_c_signature(match.group(1),
                                               match.group(2),
                                               match.group(3))
        for match in _c_function_pattern(terminator).finditer(
            _strip_c_comments(code))
    }


def _find_matching_brace(code, open_index):
    depth = 0
    index = open_index

    while index < len(code):
        char = code[index]

        if char in ('"', "'"):
            quote = char
            index += 1

            while index < len(code):
                char = code[index]
                index += 1

                if char == '\\' and index < len(code):
                    index += 1
                elif char == quote:
                    break
            continue

        if char == '{':
            depth += 1
        elif char == '}':
            depth -= 1

            if depth == 0:
                return index

        index += 1

    raise AssertionError('Unbalanced braces in C code')


def _parse_c_function_bodies(code):
    """Map defined function names to (signature, compact body)."""
    stripped = _strip_c_comments(code)
    functions = {}

    for match in _c_function_pattern('{').finditer(stripped):
        body_start = match.end()
        body_end = _find_matching_brace(stripped, body_start - 1)
        functions[match.group(2)] = (
            _normalize_c_signature(match.group(1),
                                   match.group(2),
                                   match.group(3)),
            _compact_c(stripped[body_start:body_end]))

    return functions


def _return_statement_pattern(value):
    value = str(value)

    if value.startswith('-'):
        escaped = r'-\s*' + re.escape(value[1:])
    else:
        escaped = re.escape(value)

    return rf'\breturn\s*\(*\s*{escaped}\s*\)*\s*;'


def _if_branch(body, pattern):
    match = re.search(pattern, body)

    if match is None:
        raise AssertionError(f'No match for {pattern!r} in {body!r}')

    index = match.end()

    while index < len(body) and body[index].isspace():
        index += 1

    if index < len(body) and body[index] == '{':
        end = _find_matching_brace(body, index)
        return body[index:end + 1], body[end + 1:], match

    semicolon = body.find(';', index)

    if semicolon == -1:
        raise AssertionError(f'No statement after {pattern!r} in {body!r}')

    return body[index:semicolon + 1], body[semicolon + 1:], match


def _short_buffer_branch_ok(body, length, success_value):
    pattern = rf'\bif\s*\(\s*\(*\s*size\s*<\s*{length}u\s*\)*\s*\)'

    try:
        branch, remainder, _match = _if_branch(body, pattern)
    except AssertionError:
        return False

    branch = branch.strip()

    if branch.startswith('{'):
        if not branch.endswith('}'):
            return False

        branch = branch[1:-1].strip()

    if re.fullmatch(_return_statement_pattern('-EINVAL'), branch) is None:
        return False

    return re.search(_return_statement_pattern(success_value),
                     remainder) is not None


def _find_c_struct_names(code):
    return set(re.findall(r'\bstruct\s+([A-Za-z_]\w*)\s*\{',
                          _strip_c_comments(code)))


def _parse_c_structs(code, struct_names=None):
    """Map selected struct names to {member: (type, bit field length)}."""
    structs = {}
    stripped = _strip_c_comments(code)

    for match in re.finditer(r'\bstruct\s+([A-Za-z_]\w*)\s*\{(.*?)\}\s*;',
                             stripped,
                             re.DOTALL):
        name = match.group(1)

        if struct_names is not None and name not in struct_names:
            continue

        members = {}

        for field in match.group(2).split(';'):
            field = re.sub(r'\s+', ' ', field).strip()

            if not field:
                continue

            member = re.fullmatch(
                r'([A-Za-z_]\w*)\s+([A-Za-z_]\w*)(?:\s*:\s*(\d+))?',
                field)

            if member is None:
                raise AssertionError(f'Could not parse C struct member: {field!r}')

            bit_length = (int(member.group(3))
                          if member.group(3) is not None
                          else None)
            members[member.group(2)] = (member.group(1), bit_length)

        structs[name] = members

    return structs


def _parse_c_defines(code):
    stripped = re.sub(r'\\\r?\n', ' ', _strip_c_comments(code))
    defines = {}

    for line in stripped.splitlines():
        match = re.match(
            r'^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)(?:[ \t]+(.*?))?[ \t]*$',
            line)

        if match is None:
            continue

        name = match.group(1)
        value = (match.group(2) or '').strip()

        if name in defines:
            raise AssertionError(f'Duplicate C define: {name}')

        defines[name] = value

    return defines


def _c_preprocessor_directives(code):
    stripped = re.sub(r'\\\r?\n', ' ', _strip_c_comments(code))
    directives = []

    for line in stripped.splitlines():
        line = line.strip()

        if not line.startswith('#'):
            continue

        line = re.sub(r'^#[ \t]*', '#', line)
        line = re.sub(r'[ \t]+', ' ', line)
        directives.append(line)

    return directives


def _parse_makefile(code):
    active_lines = []

    for raw_line in code.splitlines():
        line = raw_line.split('#', 1)[0].rstrip()

        if line.strip():
            active_lines.append(line)

    logical_lines = []
    pending = ''

    for line in active_lines:
        if line.endswith('\\'):
            pending += line[:-1] + ' '
        else:
            logical_lines.append(pending + line)
            pending = ''

    if pending:
        logical_lines.append(pending)

    variables = {}
    recipes = {}
    current_target = None

    for raw_line in logical_lines:
        if raw_line.startswith('\t'):
            if current_target is not None:
                recipes.setdefault(current_target, []).append(
                    re.sub(r'\s+', ' ', raw_line.strip()))
            continue

        line = raw_line.strip()

        if not line:
            continue

        match = re.match(r'^([A-Za-z_][\w.]*)\s*(\?=|:=|\+=|=)\s*(.*)$',
                         line)

        if match is not None:
            variables[match.group(1)] = re.sub(
                r'\s+', ' ', match.group(3)).strip()
            continue

        if line.endswith(':'):
            current_target = line[:-1].strip()
            recipes.setdefault(current_target, [])
        else:
            current_target = None

    return variables, recipes


def _has_balanced_header_guard(header, include_guard):
    directives = _c_preprocessor_directives(header)

    if len(directives) < 2:
        return False

    if directives[0] != f'#ifndef {include_guard}':
        return False

    if directives[1] != f'#define {include_guard}':
        return False

    if directives.count(f'#ifndef {include_guard}') != 1:
        return False

    nonempty_lines = [
        line.strip()
        for line in _strip_c_comments(header).splitlines()
        if line.strip()
    ]

    if not nonempty_lines:
        return False

    if re.fullmatch(r'#[ \t]*endif', nonempty_lines[-1]) is None:
        return False

    stack = []
    guard_closed = False

    for index, directive in enumerate(directives):
        if directive == f'#ifndef {include_guard}':
            stack.append('guard')
        elif directive.startswith(('#if ', '#ifdef ', '#ifndef ')):
            stack.append('other')
        elif directive == '#endif':
            if not stack:
                return False

            kind = stack.pop()

            if kind == 'guard':
                if index != len(directives) - 1:
                    return False

                guard_closed = True

    return guard_closed and not stack


_KNOWN_FUNCTION_SUFFIXES = (
    '_is_in_phys_range',
    '_is_in_range',
    '_encode',
    '_decode',
    '_pack',
    '_unpack',
    '_init',
)

_KNOWN_MACRO_SUFFIXES = (
    '_FRAME_ID',
    '_LENGTH',
    '_IS_EXTENDED',
    '_CYCLE_TIME_MS',
    '_NAME',
    '_CHOICE',
)


def _known_function_families(functions):
    families = {suffix: {} for suffix in _KNOWN_FUNCTION_SUFFIXES}

    for name, signature in functions.items():
        for suffix in _KNOWN_FUNCTION_SUFFIXES:
            if name.endswith(suffix):
                families[suffix][name] = signature
                break

    return families


def _expected_choice_names(signal):
    if not signal.choices:
        return {}

    items = {
        value: camel_to_snake_case(str(name)).upper()
        for value, name in signal.choices.items()
    }
    names = list(items.values())
    duplicated = {
        name for name in set(names) if names.count(name) > 1
    }
    unique = {
        value: name
        for value, name in items.items()
        if names.count(name) == 1
    }

    for value, name in items.items():
        if name in duplicated:
            name += re.sub(r'[^a-zA-Z0-9]', '_', f'_{value}')

            while name in unique.values():
                name += '_'

            unique[value] = name

    return unique


def _signal_c_types(signal, use_float, exact_integers):
    """Return the raw and physical C types of a signal."""
    if signal.is_float:
        raw_type = 'float' if signal.length in (16, 32) else 'double'
    else:
        if signal.length <= 8:
            type_length = 8
        elif signal.length <= 16:
            type_length = 16
        elif signal.length <= 32:
            type_length = 32
        else:
            type_length = 64

        prefix = '' if signal.is_signed else 'u'
        raw_type = f'{prefix}int{type_length}_t'

    exact_integer = (exact_integers
                     and not signal.is_float
                     and signal.scale == 1
                     and signal.offset == 0)

    if exact_integer:
        physical_type = raw_type
    elif use_float and raw_type != 'double':
        physical_type = 'float'
    else:
        physical_type = 'double'

    return raw_type, physical_type


class CanToolsCommandLineTest(unittest.TestCase):
    maxDiff = None

    def assert_c_source_structure(self,
                                  database,
                                  header,
                                  source,
                                  database_name,
                                  floating_point_numbers=True,
                                  bit_fields=False,
                                  use_float=False,
                                  node_name=None,
                                  use_round=False,
                                  exact_integers=True):
        """Assert the generated C API, structs, macros and bodies."""
        upper_database_name = database_name.upper()
        expected_functions = {}
        expected_families = {
            suffix: {} for suffix in _KNOWN_FUNCTION_SUFFIXES
        }
        expected_structs = {}
        expected_macros = {}
        all_message_struct_names = set()
        source_bodies = _parse_c_function_bodies(source)

        def add_function(return_type, name, parameters):
            signature = _normalize_c_signature(return_type, name, parameters)
            expected_functions[name] = signature

            for suffix in _KNOWN_FUNCTION_SUFFIXES:
                if name.endswith(suffix):
                    expected_families[suffix][name] = signature
                    break

        def function_body(name):
            self.assertIn(name, source_bodies)
            return source_bodies[name][1]

        for message in database.messages:
            message_name = camel_to_snake_case(message.name)
            upper_message_name = message_name.upper()
            struct_name = f'{database_name}_{message_name}_t'
            all_message_struct_names.add(struct_name)
            is_sender = node_name is None or node_name in message.senders
            is_receiver = node_name is None or node_name in message.receivers

            if not (is_sender or is_receiver):
                continue

            macro_prefix = f'{upper_database_name}_{upper_message_name}'
            expected_macros[f'{macro_prefix}_FRAME_ID'] = (
                f'(0x{message.frame_id:02x}u)')
            expected_macros[f'{macro_prefix}_LENGTH'] = f'({message.length}u)'
            expected_macros[f'{macro_prefix}_IS_EXTENDED'] = (
                f'({int(bool(message.is_extended_frame))})')
            expected_macros[f'{macro_prefix}_NAME'] = f'"{message.name}"'

            if message.cycle_time is not None:
                expected_macros[f'{macro_prefix}_CYCLE_TIME_MS'] = (
                    f'({message.cycle_time}u)')

            members = {}
            received_members = set()
            signal_members = {}

            for signal in message.signals:
                signal_name = camel_to_snake_case(signal.name)
                signal_members[signal_name] = signal
                expected_macros[f'{macro_prefix}_{signal_name.upper()}_NAME'] = (
                    f'"{signal.name}"')

                for value, choice_name in _expected_choice_names(signal).items():
                    choice_value = (f'({value})'
                                    if signal.is_signed
                                    else f'({value}u)')
                    expected_macros[
                        f'{macro_prefix}_{signal_name.upper()}_'
                        f'{choice_name}_CHOICE'] = choice_value

                raw_type, physical_type = _signal_c_types(signal,
                                                          use_float,
                                                          exact_integers)
                exact_integer = (exact_integers
                                 and not signal.is_float
                                 and signal.scale == 1
                                 and signal.offset == 0)
                bit_length = (signal.length
                              if bit_fields and not signal.is_float
                              else None)
                members[signal_name] = (raw_type, bit_length)

                receives_signal = (
                    node_name is None
                    or node_name in (signal.receivers
                                     or message.message_receivers))

                if receives_signal:
                    received_members.add(signal_name)

                if not (is_sender or receives_signal):
                    continue

                name = f'{database_name}_{message_name}_{signal_name}'

                if floating_point_numbers:
                    if is_sender:
                        encode_name = f'{name}_encode'
                        add_function(raw_type,
                                     encode_name,
                                     f'{physical_type} value')
                        body = function_body(encode_name)
                        self.assertRegex(body, r'\breturn\b')
                        should_round = (use_round
                                        and not signal.is_float
                                        and not exact_integer)

                        if should_round:
                            round_function = ('roundf'
                                              if physical_type == 'float'
                                              else 'round')
                            self.assertRegex(
                                body,
                                rf'\b{round_function}\s*\(')
                        else:
                            self.assertNotRegex(body, r'\broundf?\s*\(')

                    if receives_signal:
                        decode_name = f'{name}_decode'
                        add_function(physical_type,
                                     decode_name,
                                     f'{raw_type} value')
                        self.assertRegex(function_body(decode_name),
                                         r'\breturn\b')

                range_name = f'{name}_is_in_range'
                add_function('bool',
                             range_name,
                             f'{raw_type} value')
                self.assertRegex(function_body(range_name), r'\breturn\b')

                phys_range_name = f'{name}_is_in_phys_range'
                add_function('bool',
                             phys_range_name,
                             f'{physical_type} value')
                self.assertRegex(function_body(phys_range_name), r'\breturn\b')

            if not members:
                members = {'dummy': ('uint8_t', None)}

            expected_structs[struct_name] = members
            message_prefix = f'{database_name}_{message_name}'

            if is_sender:
                pack_name = f'{message_prefix}_pack'
                add_function('int',
                             pack_name,
                             'uint8_t *dst_p, '
                             f'const struct {struct_name} *src_p, '
                             'size_t size')
                body = function_body(pack_name)

                if message.length > 0:
                    self.assertTrue(
                        _short_buffer_branch_ok(body,
                                                message.length,
                                                message.length),
                        body)
                    self.assertRegex(
                        body,
                        rf'\bmemset\s*\(\s*&\s*dst_p\s*\[\s*0\s*\]\s*,'
                        rf'\s*0\s*,\s*{message.length}\s*\)')
                else:
                    self.assertRegex(body, _return_statement_pattern('0'))

                for signal_name in signal_members:
                    self.assertRegex(
                        body,
                        rf'\bsrc_p\s*->\s*{re.escape(signal_name)}\b')

            if is_receiver:
                unpack_name = f'{message_prefix}_unpack'
                add_function('int',
                             unpack_name,
                             f'struct {struct_name} *dst_p, '
                             'const uint8_t *src_p, size_t size')
                body = function_body(unpack_name)

                if message.length > 0:
                    self.assertTrue(
                        _short_buffer_branch_ok(body, message.length, 0),
                        body)
                else:
                    self.assertRegex(body, _return_statement_pattern('0'))

                for signal_name in signal_members:
                    field = rf'\bdst_p\s*->\s*{re.escape(signal_name)}\b'

                    if signal_name in received_members:
                        self.assertRegex(body, field)
                    else:
                        self.assertNotRegex(body, field)

            init_name = f'{message_prefix}_init'
            add_function('int',
                         init_name,
                         f'struct {struct_name} *msg_p')
            body = function_body(init_name)
            branch, remainder, _match = _if_branch(
                body, r'\bif\s*\(\s*\(*\s*msg_p\s*==\s*NULL\s*\)*\s*\)')
            branch = branch.strip()

            if branch.startswith('{'):
                self.assertTrue(branch.endswith('}'))
                branch = branch[1:-1].strip()

            self.assertRegex(branch,
                             rf'^{_return_statement_pattern("-1")}$')
            self.assertRegex(
                remainder,
                rf'\bmemset\s*\(\s*msg_p\s*,\s*0\s*,\s*sizeof\s*\(\s*'
                rf'struct\s+{re.escape(struct_name)}\s*\)\s*\)')
            self.assertRegex(remainder, _return_statement_pattern('0'))

            for signal_name, signal in signal_members.items():
                if signal.raw_initial:
                    self.assertRegex(
                        body,
                        rf'\bmsg_p\s*->\s*{re.escape(signal_name)}\s*=\s*'
                        rf'{re.escape(str(signal.raw_initial))}\s*;')

        include_guard = f'{upper_database_name}_H'
        header_directives = _c_preprocessor_directives(header)
        source_directives = _c_preprocessor_directives(source)

        for include in ('#include <stdint.h>',
                        '#include <stdbool.h>',
                        '#include <stddef.h>'):
            self.assertIn(include, header_directives)

        self.assertTrue(
            _has_balanced_header_guard(header, include_guard),
            f'Header guard {include_guard} does not enclose the header')

        self.assertIn('#include <string.h>', source_directives)
        self.assertIn(f'#include "{database_name}.h"', source_directives)

        if use_round:
            self.assertIn('#include <math.h>', source_directives)
        else:
            self.assertNotIn('#include <math.h>', source_directives)
            self.assertNotRegex(_compact_c(source), r'\broundf?\s*\(')

        defines = _parse_c_defines(header)
        self.assertIn(include_guard, defines)
        self.assertEqual(defines[include_guard], '')
        self.assertEqual(defines.get('EINVAL'), '22')

        for macro_name, value in expected_macros.items():
            self.assertIn(macro_name, defines)
            self.assertEqual(defines[macro_name], value)

        actual_known_macros = {
            name for name in defines
            if name.endswith(_KNOWN_MACRO_SUFFIXES)
        }
        self.assertEqual(actual_known_macros, set(expected_macros))

        actual_struct_names = _find_c_struct_names(header)
        message_struct_names = actual_struct_names & all_message_struct_names
        self.assertEqual(message_struct_names, set(expected_structs))
        actual_structs = _parse_c_structs(header, set(expected_structs))

        for struct_name, expected_members in expected_structs.items():
            self.assertIn(struct_name, actual_structs)
            self.assertEqual(actual_structs[struct_name], expected_members)

        header_functions = _parse_c_functions(header, ';')
        header_families = _known_function_families(header_functions)
        public_source_functions = {
            name: signature
            for name, (signature, _body) in source_bodies.items()
            if not signature.startswith('static ')
        }
        source_families = _known_function_families(public_source_functions)

        for suffix in _KNOWN_FUNCTION_SUFFIXES:
            self.assertEqual(header_families[suffix],
                             expected_families[suffix])
            self.assertEqual(source_families[suffix],
                             expected_families[suffix])

    def assert_c_source_matches_database(self,
                                         database_path,
                                         output_directory,
                                         basename,
                                         **options):
        database = cantools.database.load_file(database_path)
        header = (Path(output_directory) / f'{basename}.h').read_text(
            encoding='utf-8')
        source = (Path(output_directory) / f'{basename}.c').read_text(
            encoding='utf-8')
        self.assert_c_source_structure(database,
                                       header,
                                       source,
                                       basename,
                                       **options)

    def test_c_source_parser_helpers(self):
        code = """\
/*
 * comment with // and "quote"
 */
struct demo_t {
    uint8_t field1;
    uint16_t field2 : 3;
} ;
struct ignored_t {
    not a valid member declaration
};

static int helper(
    int value)
{
    const char *text = "/* not a comment */ // also not";
    if (value) {
        return value;
    }
    return 0;
}

    int indented_proto (
        const uint8_t * value,
        size_t size
    ) ;

    int indented_proto(
        const uint8_t *value,
        size_t size)
    {
        // round( in a line comment
        return 1;
    }
"""
        stripped = _strip_c_comments(code)
        self.assertIn('"/* not a comment */ // also not"', stripped)
        self.assertIn('indented_proto', stripped)
        self.assertNotIn('round(', stripped)
        self.assertEqual(_compact_c('int a/* comment */b;'), 'int a b;')
        self.assertEqual(_compact_c('int a; // trailing comment'),
                         'int a;')
        self.assertEqual(_compact_c('#define S "a // b /* c */"'),
                         '#define S "a // b /* c */"')
        self.assertEqual(
            _parse_c_functions(code, ';'),
            {
                'indented_proto': (
                    'int indented_proto(const uint8_t*value, size_t size)')
            })
        bodies = _parse_c_function_bodies(code)
        self.assertIn('helper', bodies)
        self.assertIn('indented_proto', bodies)
        self.assertEqual(
            bodies['indented_proto'][0],
            'int indented_proto(const uint8_t*value, size_t size)')
        self.assertNotIn('round(', bodies['indented_proto'][1])
        self.assertEqual(
            _parse_c_structs(code, {'demo_t'}),
            {
                'demo_t': {
                    'field1': ('uint8_t', None),
                    'field2': ('uint16_t', 3),
                }
            })
        self.assertEqual(_find_c_struct_names(code), {'demo_t', 'ignored_t'})
        define_code = """\
#define EMPTY
#define GUARD_H
#define FOO (1u) /* comment */
#define TEXT "a // b /* c */"
#define NEXT \\
    (2u)
"""
        self.assertEqual(
            _parse_c_defines(define_code),
            {
                'EMPTY': '',
                'GUARD_H': '',
                'FOO': '(1u)',
                'TEXT': '"a // b /* c */"',
                'NEXT': '(2u)',
            })
        directives = _c_preprocessor_directives("""\
/* header */
#ifndef GUARD_H
#define GUARD_H
#    define EINVAL 22
#ifdef __cplusplus
#endif
#endif
""")
        self.assertEqual(
            directives,
            [
                '#ifndef GUARD_H',
                '#define GUARD_H',
                '#define EINVAL 22',
                '#ifdef __cplusplus',
                '#endif',
                '#endif',
            ])
        makefile = """\
# C_SOURCES = commented.c
CC = clang
EXE = fuzzer
C_SOURCES = \\
\tone.c \\
\ttwo.c # trailing comment
CFLAGS = -g -fsanitize=address,fuzzer
all:
\t$(CC) $(CFLAGS) $(C_SOURCES) -o $(EXE)
"""
        variables, recipes = _parse_makefile(makefile)
        self.assertEqual(variables['CC'], 'clang')
        self.assertEqual(variables['EXE'], 'fuzzer')
        self.assertEqual(variables['C_SOURCES'], 'one.c two.c')
        self.assertEqual(variables['CFLAGS'], '-g -fsanitize=address,fuzzer')
        self.assertEqual(recipes['all'],
                         ['$(CC) $(CFLAGS) $(C_SOURCES) -o $(EXE)'])
        spaced_makefile = makefile.replace(
            '\t$(CC) $(CFLAGS) $(C_SOURCES) -o $(EXE)',
            '\t$(CC)   $(CFLAGS)  $(C_SOURCES)   -o  $(EXE)')
        variables, recipes = _parse_makefile(spaced_makefile)
        self.assertEqual(recipes['all'],
                         ['$(CC) $(CFLAGS) $(C_SOURCES) -o $(EXE)'])
        space_indented_makefile = makefile.replace(
            '\t$(CC) $(CFLAGS) $(C_SOURCES) -o $(EXE)',
            '    $(CC) $(CFLAGS) $(C_SOURCES) -o $(EXE)')
        variables, recipes = _parse_makefile(space_indented_makefile)
        self.assertEqual(recipes.get('all'), [])
        variables, _ = _parse_makefile(
            makefile.replace('EXE = fuzzer', 'EXE ='))
        self.assertEqual(variables.get('EXE'), '')
        variables, _ = _parse_makefile(
            makefile.replace('EXE = fuzzer\n', ''))
        self.assertIsNone(variables.get('EXE'))

        # The short-buffer branch must return -EINVAL and the success return
        # must follow it. Optional braces and parentheses are accepted.
        self.assertTrue(_short_buffer_branch_ok(
            'if (size < 8u) { return (-EINVAL); } '
            'memset(&dst_p[0], 0, 8); return (8);',
            8,
            8))
        self.assertTrue(_short_buffer_branch_ok(
            'if (size<8u) return -EINVAL; return 8;',
            8,
            8))
        self.assertTrue(_short_buffer_branch_ok(
            'if (size < 8u) { return (( -EINVAL )); } return ((8));',
            8,
            8))
        self.assertTrue(_short_buffer_branch_ok(
            'if ((size < 8u)) { return -EINVAL; } return 8;',
            8,
            8))
        # SYM letter-terminated pack/unpack counterexamples: reporting zero
        # bytes from the short-buffer branch must not pass.
        self.assertFalse(_short_buffer_branch_ok(
            'if (size < 8u) { return (0); } '
            'memset(&dst_p[0], 0, 8); return (8);',
            8,
            8))
        self.assertFalse(_short_buffer_branch_ok(
            'if (size < 8u) { return (0); } return (0);',
            8,
            0))
        self.assertFalse(_short_buffer_branch_ok(
            'if (size < 8u) { return (-EINVAL); }',
            8,
            8))
        self.assertFalse(_short_buffer_branch_ok('return (8);', 8, 8))
        init_branch, init_remainder, _match = _if_branch(
            'if (msg_p == NULL) { return (-1); } '
            'memset(msg_p, 0, 1); return (0);',
            r'\bif\s*\(\s*msg_p\s*==\s*NULL\s*\)')
        self.assertEqual(init_branch.strip(), '{ return (-1); }')
        self.assertRegex(init_remainder, _return_statement_pattern('0'))

        # The include guard must stay open until the final directive.
        good_header = """\
/* header */
#ifndef GUARD_H
#define GUARD_H
#ifdef __cplusplus
extern "C" {
#endif
struct demo_t {
    int member;
};
#ifdef __cplusplus
}
#endif
#endif
"""
        self.assertTrue(_has_balanced_header_guard(good_header, 'GUARD_H'))
        early_close_header = """\
#ifndef GUARD_H
#define GUARD_H
#endif
struct demo_t {
    int member;
};
#ifdef __cplusplus
}
#endif
"""
        self.assertFalse(
            _has_balanced_header_guard(early_close_header, 'GUARD_H'))
        self.assertFalse(
            _has_balanced_header_guard(good_header.rsplit('#endif', 1)[0],
                                       'GUARD_H'))

    def test_decode(self):
        argv = ['cantools', 'decode', 'tests/files/dbc/socialledge.dbc']
        input_data = """\
  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
  vcan0  064   [10]  F0 01 FF FF FF FF FF FF FF FF
  vcan0  ERROR

  vcan0  1F4   [4]  01 02 03 04
  vcan0  1F3   [3]  01 02 03
"""

        expected_output = """\
  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00 ::
SENSOR_SONARS(
    SENSOR_SONARS_mux: 0,
    SENSOR_SONARS_err_count: 15,
    SENSOR_SONARS_left: 0.0,
    SENSOR_SONARS_middle: 0.0,
    SENSOR_SONARS_right: 0.0,
    SENSOR_SONARS_rear: 0.0
)
  vcan0  064   [10]  F0 01 FF FF FF FF FF FF FF FF :: Wrong data size: 10 instead of 1 bytes
  vcan0  ERROR

  vcan0  1F4   [4]  01 02 03 04 ::
IO_DEBUG(
    IO_DEBUG_test_unsigned: 1,
    IO_DEBUG_test_enum: IO_DEBUG_test2_enum_two,
    IO_DEBUG_test_signed: 3,
    IO_DEBUG_test_float: 2.0
)
  vcan0  1F3   [3]  01 02 03 :: Unknown frame id 499 (0x1f3)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_distinguishes_standard_and_extended_frame_ids(self):
        dbase = cantools.database.Database(messages=[
            cantools.database.Message(0x123, 'Standard', 1, [
                cantools.database.Signal('standard_value', 0, 8),
            ]),
            cantools.database.Message(0x123, 'Extended', 1, [
                cantools.database.Signal('extended_value', 0, 8),
            ], is_extended_frame=True),
        ])
        argv = ['cantools', 'decode', '--single-line', 'fixture.dbc']
        input_data = 'vcan0  123  [1]  01\nvcan0  00000123  [1]  02\n'
        stdout = StringIO()
        with patch('cantools.database.load_file', return_value=dbase), \
             patch('sys.stdin', StringIO(input_data)), \
             patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()

        self.assertEqual(stdout.getvalue(),
                         'vcan0  123  [1]  01 :: Standard(standard_value: 1)\n'
                         'vcan0  00000123  [1]  02 :: Extended(extended_value: 2)\n')

    def test_decode_timestamp_absolute(self):
        argv = [
            'cantools',
            'decode',
            '--prune',
            'tests/files/dbc/socialledge.dbc'
        ]
        input_data = """\
 (2020-12-19 12:04:45.485261)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
 (2020-12-19 12:04:48.597222)  vcan0  064   [8]  F0 01 FF FF FF FF FF FF
 (2020-12-19 12:04:56.805087)  vcan0  1F4   [4]  01 02 03 04
 (2020-12-19 12:04:59.085517)  vcan0  1F3   [3]  01 02 03
"""

        expected_output = """\
 (2020-12-19 12:04:45.485261)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00 ::
SENSOR_SONARS(
    SENSOR_SONARS_mux: 0,
    SENSOR_SONARS_err_count: 15,
    SENSOR_SONARS_left: 0.0,
    SENSOR_SONARS_middle: 0.0,
    SENSOR_SONARS_right: 0.0,
    SENSOR_SONARS_rear: 0.0
)
 (2020-12-19 12:04:48.597222)  vcan0  064   [8]  F0 01 FF FF FF FF FF FF :: Wrong data size: 8 instead of 1 bytes
 (2020-12-19 12:04:56.805087)  vcan0  1F4   [4]  01 02 03 04 ::
IO_DEBUG(
    IO_DEBUG_test_unsigned: 1,
    IO_DEBUG_test_enum: two,
    IO_DEBUG_test_signed: 3,
    IO_DEBUG_test_float: 2.0
)
 (2020-12-19 12:04:59.085517)  vcan0  1F3   [3]  01 02 03 :: Unknown frame id 499 (0x1f3)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_timestamp_zero(self):
        argv = [
            'cantools',
            'decode',
            '--prune',
            'tests/files/dbc/socialledge.dbc'
        ]
        input_data = """\
 (000.000000)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
 (002.047817)  vcan0  064   [8]  F0 01 FF FF FF FF FF FF
 (012.831664)  vcan0  1F4   [4]  01 02 03 04
 (015.679614)  vcan0  1F3   [3]  01 02 03
"""

        expected_output = """\
 (000.000000)  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00 ::
SENSOR_SONARS(
    SENSOR_SONARS_mux: 0,
    SENSOR_SONARS_err_count: 15,
    SENSOR_SONARS_left: 0.0,
    SENSOR_SONARS_middle: 0.0,
    SENSOR_SONARS_right: 0.0,
    SENSOR_SONARS_rear: 0.0
)
 (002.047817)  vcan0  064   [8]  F0 01 FF FF FF FF FF FF :: Wrong data size: 8 instead of 1 bytes
 (012.831664)  vcan0  1F4   [4]  01 02 03 04 ::
IO_DEBUG(
    IO_DEBUG_test_unsigned: 1,
    IO_DEBUG_test_enum: two,
    IO_DEBUG_test_signed: 3,
    IO_DEBUG_test_float: 2.0
)
 (015.679614)  vcan0  1F3   [3]  01 02 03 :: Unknown frame id 499 (0x1f3)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_bus_databases(self):
        argv = [
            'cantools',
            'decode',
            '--single-line',
            '--bus', 'vcan0:tests/files/dbc/motohawk.dbc',
            '--bus', 'vcan1:tests/files/dbc/socialledge.dbc'
        ]
        input_data = """\
  vcan0  1F0   [8]  80 4A 0F 00 00 00 00 00
  vcan1  1F4   [4]  01 02 03 04
  vcan1  1F0   [8]  80 4A 0F 00 00 00 00 00
  vcan2  1F0   [8]  80 4A 0F 00 00 00 00 00
  vcan0  ERROR
"""

        expected_output = """\
  vcan0  1F0   [8]  80 4A 0F 00 00 00 00 00 :: ExampleMessage(Enable: Enabled, AverageRadius: 0.0 m, Temperature: 255.92 degK)
  vcan1  1F4   [4]  01 02 03 04 :: IO_DEBUG(IO_DEBUG_test_unsigned: 1, IO_DEBUG_test_enum: IO_DEBUG_test2_enum_two, IO_DEBUG_test_signed: 3, IO_DEBUG_test_float: 2.0)
  vcan1  1F0   [8]  80 4A 0F 00 00 00 00 00 :: Unknown frame id 496 (0x1f0)
  vcan2  1F0   [8]  80 4A 0F 00 00 00 00 00
  vcan0  ERROR
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_remote_frames(self):
        """Remote frames are printed like in the input, as they have no data to decode."""
        lines = [
            '  vcan0  1F0   [8]  remote request\n',
            ' (015.052211)  vcan0  1F0   [0]  remote request\n',
            '(1579857014.345944) vcan0 1F0#R8\n',
        ]

        for line in lines:
            for options in [[], ['--single-line'], ['--no-strict']]:
                with self.subTest(line=line, options=options):
                    argv = ['cantools', 'decode', *options, 'tests/files/dbc/motohawk.dbc']
                    stdout = StringIO()

                    with patch('sys.stdin', StringIO(line)), patch('sys.stdout', stdout), patch('sys.argv', argv):
                        cantools._main()

                    self.assertEqual(stdout.getvalue(), line)

    def test_decode_bus_databases_same_frame_id(self):
        def make_database(name):
            return cantools.database.Database(messages=[
                cantools.database.Message(0x123, name, 1, [
                    cantools.database.Signal(f'{name.lower()}_value', 0, 8),
                ]),
            ])

        databases = {
            'drive.dbc': make_database('Drive'),
            'body.dbc': make_database('Body'),
            'default.dbc': make_database('Default'),
        }
        argv = [
            'cantools',
            'decode',
            '--single-line',
            '--bus', 'can0:drive.dbc',
            '--bus', 'can1:body.dbc',
            'default.dbc'
        ]
        input_data = """\
(1594172461.968006) can0 123#01
(1594172461.968007) can1 123#02
(1594172461.968008) can2 123#03
"""
        stdout = StringIO()

        with patch('cantools.database.load_file',
                   side_effect=lambda filename, **kwargs: databases[filename]), \
             patch('sys.stdin', StringIO(input_data)), \
             patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()

        self.assertEqual(
            stdout.getvalue(),
            '(1594172461.968006) can0 123#01 :: Drive(drive_value: 1)\n'
            '(1594172461.968007) can1 123#02 :: Body(body_value: 2)\n'
            '(1594172461.968008) can2 123#03 :: Default(default_value: 3)\n')

    def test_decode_bus_shared_database_loaded_once(self):
        dbase = cantools.database.Database(messages=[
            cantools.database.Message(0x123, 'Shared', 1, [
                cantools.database.Signal('value', 0, 8),
            ]),
        ])
        argv = [
            'cantools',
            'decode',
            '--single-line',
            '--bus', 'can0:shared.dbc',
            '--bus', 'can1:shared.dbc',
            'shared.dbc'
        ]
        input_data = '(1594172461.968006) can0 123#01\n(1594172461.968007) can1 123#02\n'
        stdout = StringIO()

        with patch('cantools.database.load_file', return_value=dbase) as mock_load, \
             patch('sys.stdin', StringIO(input_data)), \
             patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()

        self.assertEqual(mock_load.call_count, 1)
        self.assertEqual(
            stdout.getvalue(),
            '(1594172461.968006) can0 123#01 :: Shared(value: 1)\n'
            '(1594172461.968007) can1 123#02 :: Shared(value: 2)\n')

    def test_decode_bus_errors(self):
        datatests = [
            (['--bus', 'can0'],
             "Expected CHANNEL:DATABASE, but got 'can0'"),
            (['--bus', ':tests/files/dbc/motohawk.dbc'],
             "Expected CHANNEL:DATABASE, but got ':tests/files/dbc/motohawk.dbc'"),
            (['--bus', 'can0:'],
             "Expected CHANNEL:DATABASE, but got 'can0:'"),
            (['--bus', 'can0:tests/files/dbc/motohawk.dbc',
              '--bus', 'can0:tests/files/dbc/socialledge.dbc'],
             "error: Channel 'can0' is defined more than once"),
            ([],
             'error: A database or at least one --bus option is required'),
        ]

        for argv_tail, expected_message in datatests:
            argv = ['cantools', 'decode', *argv_tail]
            stderr = StringIO()

            with self.subTest(argv=argv), \
                 patch('sys.stdin', StringIO('')), \
                 patch('sys.stderr', stderr), \
                 patch('sys.argv', argv), \
                 self.assertRaises(SystemExit) as cm:
                cantools._main()

            self.assertNotEqual(cm.exception.code, 0)
            self.assertIn(expected_message,
                          stderr.getvalue() + str(cm.exception.code))

    def test_decode_can_fd(self):
        argv = ['cantools', 'decode', 'tests/files/dbc/foobar.dbc']
        input_data = """\
  vcan0  12333 [064]  02 00 00 00 00 00 00 00 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
"""

        expected_output = """\
  vcan0  12333 [064]  02 00 00 00 00 00 00 00 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 ::
CanFd(
    Fie: 2,
    Fas: 1
)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_log_format(self):
        argv = [
            'cantools',
            'decode',
            '--prune',
            'tests/files/dbc/socialledge.dbc'
        ]
        input_data = """\
(1594172461.968006) vcan0 0C8#F000000000000000
(1594172462.968006) vcan0 0C8#F000000000000000 T
(1594172463.968006) vcan0 0C8#F000000000000000 R
(1594172462.126542) vcan0 064#F001FFFFFFFFFFFFFFFF
(1594172462.127684) vcan0 ERROR

(1594172462.356874) vcan0 1F4#01020304
(1594172462.688432) vcan0 1F3#010203
"""

        expected_output = """\
(1594172461.968006) vcan0 0C8#F000000000000000 ::
SENSOR_SONARS(
    SENSOR_SONARS_mux: 0,
    SENSOR_SONARS_err_count: 15,
    SENSOR_SONARS_left: 0.0,
    SENSOR_SONARS_middle: 0.0,
    SENSOR_SONARS_right: 0.0,
    SENSOR_SONARS_rear: 0.0
)
(1594172462.968006) vcan0 0C8#F000000000000000 T ::
SENSOR_SONARS(
    SENSOR_SONARS_mux: 0,
    SENSOR_SONARS_err_count: 15,
    SENSOR_SONARS_left: 0.0,
    SENSOR_SONARS_middle: 0.0,
    SENSOR_SONARS_right: 0.0,
    SENSOR_SONARS_rear: 0.0
)
(1594172463.968006) vcan0 0C8#F000000000000000 R ::
SENSOR_SONARS(
    SENSOR_SONARS_mux: 0,
    SENSOR_SONARS_err_count: 15,
    SENSOR_SONARS_left: 0.0,
    SENSOR_SONARS_middle: 0.0,
    SENSOR_SONARS_right: 0.0,
    SENSOR_SONARS_rear: 0.0
)
(1594172462.126542) vcan0 064#F001FFFFFFFFFFFFFFFF :: Wrong data size: 10 instead of 1 bytes
(1594172462.127684) vcan0 ERROR

(1594172462.356874) vcan0 1F4#01020304 ::
IO_DEBUG(
    IO_DEBUG_test_unsigned: 1,
    IO_DEBUG_test_enum: two,
    IO_DEBUG_test_signed: 3,
    IO_DEBUG_test_float: 2.0
)
(1594172462.688432) vcan0 1F3#010203 :: Unknown frame id 499 (0x1f3)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_unit_not_in_output_encoding(self):
        """A unit which the output encoding lacks does not stop the decoding.

        """
        dbc = (
            'VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: N\n\n'
            'BO_ 1 M: 8 N\n'
            ' SG_ Gap : 0|16@1+ (1,0) [0|0] "µm" N\n\n'
            'BO_ 2 K: 8 N\n'
            ' SG_ Speed : 0|16@1+ (1,0) [0|0] "km/h" N\n')
        input_data = (
            '  vcan0  001   [8]  10 00 00 00 00 00 00 00\n'
            '  vcan0  002   [8]  20 00 00 00 00 00 00 00\n')

        with tempfile.TemporaryDirectory() as tmpdir:
            infile = Path(tmpdir) / 'unit.dbc'
            infile.write_text(dbc, encoding='utf-8')
            argv = ['cantools', 'decode', '-e', 'utf-8', '-s', str(infile)]

            for encoding, unit in [('cp932', '\\xb5m'), ('utf-8', 'µm')]:
                with self.subTest(encoding=encoding):
                    raw = io.BytesIO()
                    stdout = io.TextIOWrapper(raw, encoding=encoding)

                    with patch('sys.stdin', StringIO(input_data)), \
                         patch('sys.stdout', stdout), \
                         patch('sys.argv', argv):
                        cantools._main()

                    stdout.flush()
                    output = raw.getvalue().decode(encoding)
                    self.assertIn(f'Gap: 16 {unit}', output)
                    self.assertIn('Speed: 32 km/h', output)

    def test_decode_stdout_error_handlers(self):
        """Undecodable bytes of the input are printed unchanged and
        characters which the output encoding lacks are escaped, unless
        the user has chosen another error handler.

        """
        dbc = (
            'VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: N\n\n'
            'BO_ 1 M: 8 N\n'
            ' SG_ Gap : 0|16@1+ (1,0) [0|0] "µm" N\n')
        frame = b'  vcan0  001   [8]  10 00 00 00 00 00 00 00'

        # Python uses "surrogateescape" on Windows, in UTF-8 mode and in
        # the C and POSIX locales.
        datas = [
            ('cp932', 'surrogateescape', b'\x81', b'\\xb5m'),
            ('cp1252', 'surrogateescape', b'\x81', b'\xb5m'),
            ('ascii', 'surrogateescape', b'\x81', b'\\xb5m'),
            ('utf-8', 'surrogateescape', b'\x81', b'\xc2\xb5m'),
            ('ascii', 'strict', b'\\udc81', b'\\xb5m'),
            ('ascii', 'replace', b'?', b'?m'),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            infile = Path(tmpdir) / 'unit.dbc'
            infile.write_text(dbc, encoding='utf-8')
            argv = ['cantools', 'decode', '-e', 'utf-8', '-s', str(infile)]

            for encoding, errors, comment, unit in datas:
                with self.subTest(encoding=encoding, errors=errors):
                    raw = io.BytesIO()
                    stdin = io.TextIOWrapper(
                        io.BytesIO(b'# \x81\n' + frame + b'\n'),
                        encoding=encoding, errors='surrogateescape')
                    stdout = io.TextIOWrapper(
                        raw, encoding=encoding, errors=errors)

                    with patch('sys.stdin', stdin), \
                         patch('sys.stdout', stdout), \
                         patch('sys.argv', argv):
                        cantools._main()

                    stdout.flush()
                    self.assertEqual(
                        raw.getvalue().splitlines(),
                        [b'# ' + comment,
                         frame + b' :: M(Gap: 16 ' + unit + b')'])

    def test_escape_unencodable(self):
        """Undecodable bytes and characters which the output encoding
        lacks can be next to each other.

        """
        codecs.register_error('cantools.test',
                              cantools._escape_unencodable)

        datas = [
            ('\udc80µ', b'\x80\\xb5'),
            ('µ\udcff', b'\\xb5\xff'),
            ('a\udc81\udc82µ€\udc83b', b'a\x81\x82\\xb5\\u20ac\x83b'),
        ]

        for text, expected in datas:
            with self.subTest(text=ascii(text)):
                self.assertEqual(text.encode('ascii', 'cantools.test'),
                                 expected)

    def test_single_line_decode(self):
        argv = [
            'cantools',
            'decode',
            '--prune',
            '--single-line',
            'tests/files/dbc/socialledge.dbc'
        ]

        input_data = """\
  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00
  vcan0  064   [10]  F0 01 FF FF FF FF FF FF FF FF
  vcan0  ERROR

  vcan0  1F4   [4]  01 02 03 04
  vcan0  1F3   [3]  01 02 03
"""

        expected_output = """\
  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00 :: SENSOR_SONARS(SENSOR_SONARS_mux: 0, SENSOR_SONARS_err_count: 15, SENSOR_SONARS_left: 0.0, SENSOR_SONARS_middle: 0.0, SENSOR_SONARS_right: 0.0, SENSOR_SONARS_rear: 0.0)
  vcan0  064   [10]  F0 01 FF FF FF FF FF FF FF FF :: Wrong data size: 10 instead of 1 bytes
  vcan0  ERROR

  vcan0  1F4   [4]  01 02 03 04 :: IO_DEBUG(IO_DEBUG_test_unsigned: 1, IO_DEBUG_test_enum: two, IO_DEBUG_test_signed: 3, IO_DEBUG_test_float: 2.0)
  vcan0  1F3   [3]  01 02 03 :: Unknown frame id 499 (0x1f3)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_single_line_decode_log_format(self):
        argv = [
            'cantools',
            'decode',
            '--prune',
            '--single-line',
            'tests/files/dbc/socialledge.dbc'
        ]

        input_data = """\
(1594172461.968006) vcan0 0C8#F000000000000000
(1594172462.126542) vcan0 064#F001FFFFFFFFFFFFFFFF
(1594172462.127684) vcan0 ERROR

(1594172462.356874) vcan0 1F4#01020304
(1594172462.688432) vcan0 1F3#010203
"""

        expected_output = """\
(1594172461.968006) vcan0 0C8#F000000000000000 :: SENSOR_SONARS(SENSOR_SONARS_mux: 0, SENSOR_SONARS_err_count: 15, SENSOR_SONARS_left: 0.0, SENSOR_SONARS_middle: 0.0, SENSOR_SONARS_right: 0.0, SENSOR_SONARS_rear: 0.0)
(1594172462.126542) vcan0 064#F001FFFFFFFFFFFFFFFF :: Wrong data size: 10 instead of 1 bytes
(1594172462.127684) vcan0 ERROR

(1594172462.356874) vcan0 1F4#01020304 :: IO_DEBUG(IO_DEBUG_test_unsigned: 1, IO_DEBUG_test_enum: two, IO_DEBUG_test_signed: 3, IO_DEBUG_test_float: 2.0)
(1594172462.688432) vcan0 1F3#010203 :: Unknown frame id 499 (0x1f3)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_muxed_data(self):
        argv = [
            'cantools',
            'decode',
            'tests/files/dbc/msxii_system_can.dbc'
        ]

        input_data = """\
  vcan0  401   [6]  00 00 98 98 0B 00
  vcan0  401   [6]  01 00 9C 98 0A 00
  vcan0  401   [6]  02 00 B5 98 0A 00
  vcan0  401   [6]  03 00 9D 98 0A 00
  vcan0  401   [6]  04 00 CB 98 0B 00
  vcan0  401   [6]  05 00 C5 98 0B 00
  vcan0  401   [6]  06 00 35 9A EA 59
  vcan0  401   [6]  07 00 B1 98 FA 59
  vcan0  401   [6]  08 00 A5 98 0B 00
  vcan0  401   [6]  09 00 73 99 0C 00
  vcan0  401   [6]  0A 00 66 98 0B 00
  vcan0  401   [6]  0B 00 65 96 0B 00
  vcan0  401   [6]  0C 00 72 99 B3 5A
  vcan0  401   [6]  0D 00 04 99 9D 5A
  vcan0  401   [6]  0E 00 F8 9A C4 5A
  vcan0  401   [6]  0F 00 3B 9C 89 5A
  vcan0  401   [6]  10 00 8E 9A DE 5A
  vcan0  401   [6]  11 00 E8 9B DE 5A
  vcan0  401   [6]  12 00 D5 99 C9 59
  vcan0  401   [6]  13 00 EE 99 0D 5A
  vcan0  401   [6]  14 00 83 99 02 5A
  vcan0  401   [6]  15 00 97 99 12 5A
  vcan0  401   [6]  16 00 F6 99 0C 5A
  vcan0  401   [6]  17 00 0E 9B C4 59
  vcan0  401   [6]  18 00 68 9A 42 5A
  vcan0  401   [6]  19 00 83 99 22 5A
  vcan0  401   [6]  1A 00 85 99 3D 5A
  vcan0  401   [6]  1B 00 EF 99 2F 5A
  vcan0  401   [6]  1C 00 7E 99 50 5A
  vcan0  401   [6]  1D 00 39 9A 21 5A
  vcan0  401   [6]  1E 00 44 99 F9 59
  vcan0  401   [6]  1F 00 60 99 1B 5A
  vcan0  401   [6]  20 00 42 99 0A 5A
  vcan0  401   [6]  21 00 C3 9A 33 5A
  vcan0  401   [6]  22 00 3D 99 1A 5A
  vcan0  401   [6]  23 00 59 99 5C 5A
"""

        expected_output = """\
  vcan0  401   [6]  00 00 98 98 0B 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 0,
    MODULE_VOLTAGE_00: 39064,
    MODULE_TEMP_00: 11
)
  vcan0  401   [6]  01 00 9C 98 0A 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 1,
    MODULE_VOLTAGE_01: 39068,
    MODULE_TEMP_01: 10
)
  vcan0  401   [6]  02 00 B5 98 0A 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 2,
    MODULE_VOLTAGE_02: 39093,
    MODULE_TEMP_02: 10
)
  vcan0  401   [6]  03 00 9D 98 0A 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 3,
    MODULE_VOLTAGE_03: 39069,
    MODULE_TEMP_03: 10
)
  vcan0  401   [6]  04 00 CB 98 0B 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 4,
    MODULE_VOLTAGE_04: 39115,
    MODULE_TEMP_04: 11
)
  vcan0  401   [6]  05 00 C5 98 0B 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 5,
    MODULE_VOLTAGE_05: 39109,
    MODULE_TEMP_05: 11
)
  vcan0  401   [6]  06 00 35 9A EA 59 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 6,
    MODULE_VOLTAGE_06: 39477,
    MODULE_TEMP_06: 23018
)
  vcan0  401   [6]  07 00 B1 98 FA 59 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 7,
    MODULE_VOLTAGE_07: 39089,
    MODULE_TEMP_07: 23034
)
  vcan0  401   [6]  08 00 A5 98 0B 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 8,
    MODULE_VOLTAGE_08: 39077,
    MODULE_TEMP_08: 11
)
  vcan0  401   [6]  09 00 73 99 0C 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 9,
    MODULE_VOLTAGE_09: 39283,
    MODULE_TEMP_09: 12
)
  vcan0  401   [6]  0A 00 66 98 0B 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 10,
    MODULE_VOLTAGE_10: 39014,
    MODULE_TEMP_10: 11
)
  vcan0  401   [6]  0B 00 65 96 0B 00 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 11,
    MODULE_VOLTAGE_11: 38501,
    MODULE_TEMP_11: 11
)
  vcan0  401   [6]  0C 00 72 99 B3 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 12,
    MODULE_VOLTAGE_12: 39282,
    MODULE_TEMP_12: 23219
)
  vcan0  401   [6]  0D 00 04 99 9D 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 13,
    MODULE_VOLTAGE_13: 39172,
    MODULE_TEMP_13: 23197
)
  vcan0  401   [6]  0E 00 F8 9A C4 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 14,
    MODULE_VOLTAGE_14: 39672,
    MODULE_TEMP_14: 23236
)
  vcan0  401   [6]  0F 00 3B 9C 89 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 15,
    MODULE_VOLTAGE_15: 39995,
    MODULE_TEMP_15: 23177
)
  vcan0  401   [6]  10 00 8E 9A DE 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 16,
    MODULE_VOLTAGE_16: 39566,
    MODULE_TEMP_16: 23262
)
  vcan0  401   [6]  11 00 E8 9B DE 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 17,
    MODULE_VOLTAGE_17: 39912,
    MODULE_TEMP_17: 23262
)
  vcan0  401   [6]  12 00 D5 99 C9 59 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 18,
    MODULE_VOLTAGE_18: 39381,
    MODULE_TEMP_18: 22985
)
  vcan0  401   [6]  13 00 EE 99 0D 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 19,
    MODULE_VOLTAGE_19: 39406,
    MODULE_TEMP_19: 23053
)
  vcan0  401   [6]  14 00 83 99 02 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 20,
    MODULE_VOLTAGE_20: 39299,
    MODULE_TEMP_20: 23042
)
  vcan0  401   [6]  15 00 97 99 12 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 21,
    MODULE_VOLTAGE_21: 39319,
    MODULE_TEMP_21: 23058
)
  vcan0  401   [6]  16 00 F6 99 0C 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 22,
    MODULE_VOLTAGE_22: 39414,
    MODULE_TEMP_22: 23052
)
  vcan0  401   [6]  17 00 0E 9B C4 59 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 23,
    MODULE_VOLTAGE_23: 39694,
    MODULE_TEMP_23: 22980
)
  vcan0  401   [6]  18 00 68 9A 42 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 24,
    MODULE_VOLTAGE_24: 39528,
    MODULE_TEMP_24: 23106
)
  vcan0  401   [6]  19 00 83 99 22 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 25,
    MODULE_VOLTAGE_25: 39299,
    MODULE_TEMP_25: 23074
)
  vcan0  401   [6]  1A 00 85 99 3D 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 26,
    MODULE_VOLTAGE_26: 39301,
    MODULE_TEMP_26: 23101
)
  vcan0  401   [6]  1B 00 EF 99 2F 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 27,
    MODULE_VOLTAGE_27: 39407,
    MODULE_TEMP_27: 23087
)
  vcan0  401   [6]  1C 00 7E 99 50 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 28,
    MODULE_VOLTAGE_28: 39294,
    MODULE_TEMP_28: 23120
)
  vcan0  401   [6]  1D 00 39 9A 21 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 29,
    MODULE_VOLTAGE_29: 39481,
    MODULE_TEMP_29: 23073
)
  vcan0  401   [6]  1E 00 44 99 F9 59 ::
BATTERY_VT(
    BATTERY_VT_INDEX: 30,
    MODULE_VOLTAGE_30: 39236,
    MODULE_TEMP_30: 23033
)
  vcan0  401   [6]  1F 00 60 99 1B 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 31,
    MODULE_VOLTAGE_31: 39264,
    MODULE_TEMP_31: 23067
)
  vcan0  401   [6]  20 00 42 99 0A 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 32,
    MODULE_VOLTAGE_32: 39234,
    MODULE_TEMP_32: 23050
)
  vcan0  401   [6]  21 00 C3 9A 33 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 33,
    MODULE_VOLTAGE_33: 39619,
    MODULE_TEMP_33: 23091
)
  vcan0  401   [6]  22 00 3D 99 1A 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 34,
    MODULE_VOLTAGE_34: 39229,
    MODULE_TEMP_34: 23066
)
  vcan0  401   [6]  23 00 59 99 5C 5A ::
BATTERY_VT(
    BATTERY_VT_INDEX: 35,
    MODULE_VOLTAGE_35: 39257,
    MODULE_TEMP_35: 23132
)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_single_line_muxed_data(self):
        argv = [
            'cantools',
            'decode',
            '--single-line',
            'tests/files/dbc/msxii_system_can.dbc'
        ]

        input_data = """\
  vcan0  401   [6]  00 00 98 98 0B 00
  vcan0  401   [6]  01 00 9C 98 0A 00
  vcan0  401   [6]  02 00 B5 98 0A 00
  vcan0  401   [6]  03 00 9D 98 0A 00
  vcan0  401   [6]  04 00 CB 98 0B 00
  vcan0  401   [6]  05 00 C5 98 0B 00
  vcan0  401   [6]  06 00 35 9A EA 59
  vcan0  401   [6]  07 00 B1 98 FA 59
  vcan0  401   [6]  08 00 A5 98 0B 00
  vcan0  401   [6]  09 00 73 99 0C 00
  vcan0  401   [6]  0A 00 66 98 0B 00
  vcan0  401   [6]  0B 00 65 96 0B 00
  vcan0  401   [6]  0C 00 72 99 B3 5A
  vcan0  401   [6]  0D 00 04 99 9D 5A
  vcan0  401   [6]  0E 00 F8 9A C4 5A
  vcan0  401   [6]  0F 00 3B 9C 89 5A
  vcan0  401   [6]  10 00 8E 9A DE 5A
  vcan0  401   [6]  11 00 E8 9B DE 5A
  vcan0  401   [6]  12 00 D5 99 C9 59
  vcan0  401   [6]  13 00 EE 99 0D 5A
  vcan0  401   [6]  14 00 83 99 02 5A
  vcan0  401   [6]  15 00 97 99 12 5A
  vcan0  401   [6]  16 00 F6 99 0C 5A
  vcan0  401   [6]  17 00 0E 9B C4 59
  vcan0  401   [6]  18 00 68 9A 42 5A
  vcan0  401   [6]  19 00 83 99 22 5A
  vcan0  401   [6]  1A 00 85 99 3D 5A
  vcan0  401   [6]  1B 00 EF 99 2F 5A
  vcan0  401   [6]  1C 00 7E 99 50 5A
  vcan0  401   [6]  1D 00 39 9A 21 5A
  vcan0  401   [6]  1E 00 44 99 F9 59
  vcan0  401   [6]  1F 00 60 99 1B 5A
  vcan0  401   [6]  20 00 42 99 0A 5A
  vcan0  401   [6]  21 00 C3 9A 33 5A
  vcan0  401   [6]  22 00 3D 99 1A 5A
  vcan0  401   [6]  23 00 59 99 5C 5A
"""

        expected_output = """\
  vcan0  401   [6]  00 00 98 98 0B 00 :: BATTERY_VT(BATTERY_VT_INDEX: 0, MODULE_VOLTAGE_00: 39064, MODULE_TEMP_00: 11)
  vcan0  401   [6]  01 00 9C 98 0A 00 :: BATTERY_VT(BATTERY_VT_INDEX: 1, MODULE_VOLTAGE_01: 39068, MODULE_TEMP_01: 10)
  vcan0  401   [6]  02 00 B5 98 0A 00 :: BATTERY_VT(BATTERY_VT_INDEX: 2, MODULE_VOLTAGE_02: 39093, MODULE_TEMP_02: 10)
  vcan0  401   [6]  03 00 9D 98 0A 00 :: BATTERY_VT(BATTERY_VT_INDEX: 3, MODULE_VOLTAGE_03: 39069, MODULE_TEMP_03: 10)
  vcan0  401   [6]  04 00 CB 98 0B 00 :: BATTERY_VT(BATTERY_VT_INDEX: 4, MODULE_VOLTAGE_04: 39115, MODULE_TEMP_04: 11)
  vcan0  401   [6]  05 00 C5 98 0B 00 :: BATTERY_VT(BATTERY_VT_INDEX: 5, MODULE_VOLTAGE_05: 39109, MODULE_TEMP_05: 11)
  vcan0  401   [6]  06 00 35 9A EA 59 :: BATTERY_VT(BATTERY_VT_INDEX: 6, MODULE_VOLTAGE_06: 39477, MODULE_TEMP_06: 23018)
  vcan0  401   [6]  07 00 B1 98 FA 59 :: BATTERY_VT(BATTERY_VT_INDEX: 7, MODULE_VOLTAGE_07: 39089, MODULE_TEMP_07: 23034)
  vcan0  401   [6]  08 00 A5 98 0B 00 :: BATTERY_VT(BATTERY_VT_INDEX: 8, MODULE_VOLTAGE_08: 39077, MODULE_TEMP_08: 11)
  vcan0  401   [6]  09 00 73 99 0C 00 :: BATTERY_VT(BATTERY_VT_INDEX: 9, MODULE_VOLTAGE_09: 39283, MODULE_TEMP_09: 12)
  vcan0  401   [6]  0A 00 66 98 0B 00 :: BATTERY_VT(BATTERY_VT_INDEX: 10, MODULE_VOLTAGE_10: 39014, MODULE_TEMP_10: 11)
  vcan0  401   [6]  0B 00 65 96 0B 00 :: BATTERY_VT(BATTERY_VT_INDEX: 11, MODULE_VOLTAGE_11: 38501, MODULE_TEMP_11: 11)
  vcan0  401   [6]  0C 00 72 99 B3 5A :: BATTERY_VT(BATTERY_VT_INDEX: 12, MODULE_VOLTAGE_12: 39282, MODULE_TEMP_12: 23219)
  vcan0  401   [6]  0D 00 04 99 9D 5A :: BATTERY_VT(BATTERY_VT_INDEX: 13, MODULE_VOLTAGE_13: 39172, MODULE_TEMP_13: 23197)
  vcan0  401   [6]  0E 00 F8 9A C4 5A :: BATTERY_VT(BATTERY_VT_INDEX: 14, MODULE_VOLTAGE_14: 39672, MODULE_TEMP_14: 23236)
  vcan0  401   [6]  0F 00 3B 9C 89 5A :: BATTERY_VT(BATTERY_VT_INDEX: 15, MODULE_VOLTAGE_15: 39995, MODULE_TEMP_15: 23177)
  vcan0  401   [6]  10 00 8E 9A DE 5A :: BATTERY_VT(BATTERY_VT_INDEX: 16, MODULE_VOLTAGE_16: 39566, MODULE_TEMP_16: 23262)
  vcan0  401   [6]  11 00 E8 9B DE 5A :: BATTERY_VT(BATTERY_VT_INDEX: 17, MODULE_VOLTAGE_17: 39912, MODULE_TEMP_17: 23262)
  vcan0  401   [6]  12 00 D5 99 C9 59 :: BATTERY_VT(BATTERY_VT_INDEX: 18, MODULE_VOLTAGE_18: 39381, MODULE_TEMP_18: 22985)
  vcan0  401   [6]  13 00 EE 99 0D 5A :: BATTERY_VT(BATTERY_VT_INDEX: 19, MODULE_VOLTAGE_19: 39406, MODULE_TEMP_19: 23053)
  vcan0  401   [6]  14 00 83 99 02 5A :: BATTERY_VT(BATTERY_VT_INDEX: 20, MODULE_VOLTAGE_20: 39299, MODULE_TEMP_20: 23042)
  vcan0  401   [6]  15 00 97 99 12 5A :: BATTERY_VT(BATTERY_VT_INDEX: 21, MODULE_VOLTAGE_21: 39319, MODULE_TEMP_21: 23058)
  vcan0  401   [6]  16 00 F6 99 0C 5A :: BATTERY_VT(BATTERY_VT_INDEX: 22, MODULE_VOLTAGE_22: 39414, MODULE_TEMP_22: 23052)
  vcan0  401   [6]  17 00 0E 9B C4 59 :: BATTERY_VT(BATTERY_VT_INDEX: 23, MODULE_VOLTAGE_23: 39694, MODULE_TEMP_23: 22980)
  vcan0  401   [6]  18 00 68 9A 42 5A :: BATTERY_VT(BATTERY_VT_INDEX: 24, MODULE_VOLTAGE_24: 39528, MODULE_TEMP_24: 23106)
  vcan0  401   [6]  19 00 83 99 22 5A :: BATTERY_VT(BATTERY_VT_INDEX: 25, MODULE_VOLTAGE_25: 39299, MODULE_TEMP_25: 23074)
  vcan0  401   [6]  1A 00 85 99 3D 5A :: BATTERY_VT(BATTERY_VT_INDEX: 26, MODULE_VOLTAGE_26: 39301, MODULE_TEMP_26: 23101)
  vcan0  401   [6]  1B 00 EF 99 2F 5A :: BATTERY_VT(BATTERY_VT_INDEX: 27, MODULE_VOLTAGE_27: 39407, MODULE_TEMP_27: 23087)
  vcan0  401   [6]  1C 00 7E 99 50 5A :: BATTERY_VT(BATTERY_VT_INDEX: 28, MODULE_VOLTAGE_28: 39294, MODULE_TEMP_28: 23120)
  vcan0  401   [6]  1D 00 39 9A 21 5A :: BATTERY_VT(BATTERY_VT_INDEX: 29, MODULE_VOLTAGE_29: 39481, MODULE_TEMP_29: 23073)
  vcan0  401   [6]  1E 00 44 99 F9 59 :: BATTERY_VT(BATTERY_VT_INDEX: 30, MODULE_VOLTAGE_30: 39236, MODULE_TEMP_30: 23033)
  vcan0  401   [6]  1F 00 60 99 1B 5A :: BATTERY_VT(BATTERY_VT_INDEX: 31, MODULE_VOLTAGE_31: 39264, MODULE_TEMP_31: 23067)
  vcan0  401   [6]  20 00 42 99 0A 5A :: BATTERY_VT(BATTERY_VT_INDEX: 32, MODULE_VOLTAGE_32: 39234, MODULE_TEMP_32: 23050)
  vcan0  401   [6]  21 00 C3 9A 33 5A :: BATTERY_VT(BATTERY_VT_INDEX: 33, MODULE_VOLTAGE_33: 39619, MODULE_TEMP_33: 23091)
  vcan0  401   [6]  22 00 3D 99 1A 5A :: BATTERY_VT(BATTERY_VT_INDEX: 34, MODULE_VOLTAGE_34: 39229, MODULE_TEMP_34: 23066)
  vcan0  401   [6]  23 00 59 99 5C 5A :: BATTERY_VT(BATTERY_VT_INDEX: 35, MODULE_VOLTAGE_35: 39257, MODULE_TEMP_35: 23132)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_single_line_undecodable_contained_message(self):
        argv = [
            'cantools',
            'decode',
            '--single-line',
            'tests/files/arxml/system-4.2.arxml'
        ]

        input_data = """\
  vcan0  066   [8]  0A 0B 0C 04 E2 D8 7F D6
"""

        expected_output = """\
  vcan0  066   [8]  0A 0B 0C 04 E2 D8 7F D6 :: OneToContainThemAll(message1: Undecodable data: e2 d8 7f d6)
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_no_decode_choices_contained_message(self):
        argv = [
            'cantools',
            'decode',
            '--no-decode-choices',
            '--single-line',
            'tests/files/arxml/system-4.2.arxml'
        ]

        input_data = """\
  vcan0  066   [13]  0A 0B 0C 09 01 00 02 00 00 00 00 00 00
"""

        expected_output = """\
  vcan0  066   [13]  0A 0B 0C 09 01 00 02 00 00 00 00 00 00 :: OneToContainThemAll( message1(message1_SeqCounter: 1, message1_CRC: 2, signal6: 0.0 wp, signal1: 0 m, signal5: 0.0))
"""

        stdout = StringIO()

        with patch('sys.stdin', StringIO(input_data)), patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_decode_container_unpacks_once(self):
        db = cantools.database.load_file('tests/files/arxml/system-4.2.arxml')
        message = db.get_message_by_name('OneToContainThemAll')
        data = b'\n\x0b\x0c\t{\x00\xc8\x01\x04V\x0eI@'

        for single_line in (True, False):
            with (self.subTest(single_line=single_line),
                  patch.object(message,
                               'unpack_container',
                               wraps=message.unpack_container) as unpack):
                format_container_message(message,
                                         data,
                                         decode_choices=True,
                                         single_line=single_line,
                                         allow_truncated=False,
                                         allow_excess=True)
                unpack.assert_called_once_with(data,
                                               allow_truncated=False)

    def test_dump(self):
        argv = [
            'cantools',
            'dump',
            'tests/files/dbc/motohawk.dbc'
        ]

        expected_output = """\
================================= Messages =================================

  ------------------------------------------------------------------------

  Name:           ExampleMessage
  Id:             0x1f0
  Length:         8 bytes
  Cycle time:     - ms
  Senders:        PCM1
  Receivers:      FOO and PCM1
  Layout:

                          Bit

             7   6   5   4   3   2   1   0
           +---+---+---+---+---+---+---+---+
         0 |<-x|<---------------------x|<--|
           +---+---+---+---+---+---+---+---+
             |                       +-- AverageRadius
             +-- Enable
           +---+---+---+---+---+---+---+---+
         1 |-------------------------------|
           +---+---+---+---+---+---+---+---+
         2 |----------x|   |   |   |   |   |
     B     +---+---+---+---+---+---+---+---+
     y               +-- Temperature
     t     +---+---+---+---+---+---+---+---+
     e   3 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         4 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         5 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         6 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         7 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+

  Signal tree:

    -- {root}
       +-- Enable
       +-- AverageRadius
       +-- Temperature

  Signal choices:

    Enable
        0 Disabled
        1 Enabled

  ------------------------------------------------------------------------
"""

        stdout = StringIO()

        with patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    @with_fake_screen_width(screen_width=80)
    def test_dump_with_comments(self):
        argv = [
            'cantools',
            'dump',
            '--with-comments',
            'tests/files/dbc/motohawk_with_comments.dbc'
        ]

        expected_output = """\
================================= Messages =================================

  ------------------------------------------------------------------------

  Name:           ExampleMessage
  Id:             0x1f0
  Length:         8 bytes
  Cycle time:     - ms
  Senders:        PCM1
  Receivers:      FOO and PCM1
  Layout:

                          Bit

             7   6   5   4   3   2   1   0
           +---+---+---+---+---+---+---+---+
         0 |<-x|<---------------------x|<--|
           +---+---+---+---+---+---+---+---+
             |                       +-- AverageRadius
             +-- Enable
           +---+---+---+---+---+---+---+---+
         1 |-------------------------------|
           +---+---+---+---+---+---+---+---+
         2 |----------x|   |   |   |   |   |
     B     +---+---+---+---+---+---+---+---+
     y               +-- Temperature
     t     +---+---+---+---+---+---+---+---+
     e   3 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         4 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         5 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         6 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         7 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+

  Signal tree:

    -- {root}
       +-- Enable \x1b[94mEnable signal comment [-]\x1b[0m
       +-- AverageRadius \x1b[94mAverageRadius signal comment [m]\x1b[0m
       +-- Temperature \x1b[94mTemperature with a really long and complicated comment
                       that probably require many many lines in a decently wide
                       terminal [degK]\x1b[0m

  Signal choices:

    Enable
        0 Disabled
        1 Enabled

  ------------------------------------------------------------------------
"""

        stdout = StringIO()

        with patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    @with_fake_screen_width(screen_width=80)
    def test_dump_with_comments_mux(self):
        argv = [
            'cantools',
            'dump',
            '--with-comments',
            'tests/files/dbc/bus_comment.dbc'
        ]

        expected_output = """\
================================= Messages =================================

  ------------------------------------------------------------------------

  Name:           Message1
  Id:             0x123456
      Priority:       0
      PGN:            0x01200
      Source:         0x56
      Destination:    0x34
      Format:         PDU 1
  Length:         8 bytes
  Cycle time:     - ms
  Senders:        -
  Receivers:      -
  Layout:

                          Bit

             7   6   5   4   3   2   1   0
           +---+---+---+---+---+---+---+---+
         0 |<---------------------x|   |   |
           +---+---+---+---+---+---+---+---+
             +-- Multiplexor
           +---+---+---+---+---+---+---+---+
         1 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         2 |<-x|   |   |   |<-x|<-x|   |   |
           +---+---+---+---+---+---+---+---+
             |               |   +-- BIT_J
             |               +-- BIT_C
             +-- BIT_G
           +---+---+---+---+---+---+---+---+
         3 |   |   |<-x|<-x|   |<-x|   |<-x|
     B     +---+---+---+---+---+---+---+---+
     y               |   |       |       +-- BIT_L
     t               |   |       +-- BIT_A
     e               |   +-- BIT_K
                     +-- BIT_E
           +---+---+---+---+---+---+---+---+
         4 |<-x|<-x|   |   |   |   |<-x|<-x|
           +---+---+---+---+---+---+---+---+
             |   |                   |   +-- BIT_D
             |   |                   +-- BIT_B
             |   +-- BIT_H
             +-- BIT_F
           +---+---+---+---+---+---+---+---+
         5 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         6 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         7 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+

  Signal tree:

    -- {root}
       +-- Multiplexor \x1b[94mDefines data content for response messages.\x1b[0m
           +-- 8
           |   +-- BIT_J
           |   +-- BIT_C
           |   +-- BIT_G
           |   +-- BIT_L
           +-- 16
           |   +-- BIT_J
           |   +-- BIT_C
           |   +-- BIT_G
           |   +-- BIT_L
           +-- 24
               +-- BIT_J
               +-- BIT_C
               +-- BIT_G
               +-- BIT_L
               +-- BIT_A
               +-- BIT_K
               +-- BIT_E
               +-- BIT_D
               +-- BIT_B
               +-- BIT_H
               +-- BIT_F

  ------------------------------------------------------------------------
"""

        stdout = StringIO()

        with patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_dump_preserves_senders(self):
        message = cantools.database.Message(42, 'Diag', 8, [])
        with patch('sys.stdout', StringIO()) as stdout:
            _dump_can_message(message)
            self.assertEqual(message.senders, [])
            message.senders.extend(['Z', 'A'])
            _dump_can_message(message)
        self.assertIn('  Senders:        Z and A\n', stdout.getvalue())
        self.assertEqual(message.senders, ['Z', 'A'])

    def test_dump_no_sender(self):
        argv = [
            'cantools',
            'dump',
            '--no-strict',
            'tests/files/dbc/no_sender.dbc'
        ]

        expected_output = """\
================================= Messages =================================

  ------------------------------------------------------------------------

  Name:           Foo
  Id:             0x1d8
  Length:         1 bytes
  Cycle time:     - ms
  Senders:        -
  Receivers:      -
  Layout:

                          Bit

             7   6   5   4   3   2   1   0
           +---+---+---+---+---+---+---+---+
     B   0 |<-----------------------------x|
     y     +---+---+---+---+---+---+---+---+
     t       +-- signal_without_sender
     e

  Signal tree:

    -- {root}
       +-- signal_without_sender

  ------------------------------------------------------------------------
"""

        stdout = StringIO()

        with patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_dump_signal_choices(self):
        argv = [
            'cantools',
            'dump',
            '--prune',
            'tests/files/dbc/dump_signal_choices.dbc'
        ]

        expected_output = """\
================================= Messages =================================

  ------------------------------------------------------------------------

  Name:           Message0
  Id:             0x400
  Length:         8 bytes
  Cycle time:     - ms
  Senders:        Node0
  Receivers:      -
  Layout:

                          Bit

             7   6   5   4   3   2   1   0
           +---+---+---+---+---+---+---+---+
         0 |   |   |   |<---------x|<-----x|
           +---+---+---+---+---+---+---+---+
                         |           +-- FooSignal
                         +-- BarSignal
           +---+---+---+---+---+---+---+---+
         1 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
     B   2 |   |   |   |   |   |   |   |   |
     y     +---+---+---+---+---+---+---+---+
     t   3 |   |   |   |   |   |   |   |   |
     e     +---+---+---+---+---+---+---+---+
         4 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         5 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         6 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         7 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+

  Signal tree:

    -- {root}
       +-- FooSignal
       +-- BarSignal

  Signal choices:

    FooSignal
        0 A
        1 B
        2 C
        3 D

    BarSignal
        0 A
        1 B
        2 C
        3 D
        4 E
        5 F
        6 G
        7 H

  ------------------------------------------------------------------------
"""

        stdout = StringIO()

        with patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_dump_j1939(self):
        argv = [
            'cantools',
            'dump',
            'tests/files/dbc/j1939.dbc'
        ]

        expected_output = """\
================================= Messages =================================

  ------------------------------------------------------------------------

  Name:           Message1
  Id:             0x15340201
      Priority:       5
      PGN:            0x13400
      Source:         0x01
      Destination:    0x02
      Format:         PDU 1
  Length:         8 bytes
  Cycle time:     - ms
  Senders:        Node1
  Receivers:      Node2
  Layout:

                          Bit

             7   6   5   4   3   2   1   0
           +---+---+---+---+---+---+---+---+
         0 |<-----------------------------x|
           +---+---+---+---+---+---+---+---+
             +-- Signal1
           +---+---+---+---+---+---+---+---+
         1 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
     B   2 |   |   |   |   |   |   |   |   |
     y     +---+---+---+---+---+---+---+---+
     t   3 |   |   |   |   |   |   |   |   |
     e     +---+---+---+---+---+---+---+---+
         4 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         5 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         6 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         7 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+

  Signal tree:

    -- {root}
       +-- Signal1

  ------------------------------------------------------------------------

  Name:           Message2
  Id:             0x15f01002
      Priority:       5
      PGN:            0x1f010
      Source:         0x02
      Destination:    All
      Format:         PDU 2
  Length:         8 bytes
  Cycle time:     - ms
  Senders:        Node2
  Receivers:      Node1
  Layout:

                          Bit

             7   6   5   4   3   2   1   0
           +---+---+---+---+---+---+---+---+
         0 |<-----------------------------x|
           +---+---+---+---+---+---+---+---+
             +-- Signal2
           +---+---+---+---+---+---+---+---+
         1 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
     B   2 |   |   |   |   |   |   |   |   |
     y     +---+---+---+---+---+---+---+---+
     t   3 |   |   |   |   |   |   |   |   |
     e     +---+---+---+---+---+---+---+---+
         4 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         5 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         6 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+
         7 |   |   |   |   |   |   |   |   |
           +---+---+---+---+---+---+---+---+

  Signal tree:

    -- {root}
       +-- Signal2

  ------------------------------------------------------------------------
"""

        stdout = StringIO()

        with patch('sys.stdout', stdout), patch('sys.argv', argv):
            cantools._main()
            actual_output = stdout.getvalue()
            self.assertEqual(actual_output, expected_output)

    def test_convert(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # DBC to KCD.
            kcd_out_path = os.path.join(tmpdir, 'test_command_line_convert.kcd')
            argv = [
                'cantools',
                'convert',
                'tests/files/dbc/motohawk.dbc',
                kcd_out_path
            ]

            with patch('sys.argv', argv):
                cantools._main()

            db = cantools.database.Database()
            db.add_kcd_file(kcd_out_path)
            self.assertEqual(db.version, '1.0')

            # KCD to DBC.
            dbc_out_path = os.path.join(tmpdir, 'test_command_line_convert.dbc')
            argv = [
                'cantools',
                'convert',
                kcd_out_path,
                dbc_out_path
            ]

            with patch('sys.argv', argv):
                cantools._main()

            db = cantools.database.Database()
            db.add_dbc_file(dbc_out_path)
            self.assertEqual(db.version, '1.0')

    def test_convert_bad_outfile(self):
        argv = [
            'cantools',
            'convert',
            'tests/files/dbc/motohawk.dbc',
            'test_command_line_convert.foo'
        ]

        with patch('sys.argv', argv), self.assertRaises(SystemExit) as cm:
            cantools._main()

            self.assertEqual(
            str(cm.exception),
            "error: Unsupported output database format 'foo'.")

    def test_generate_c_source(self):
        databases = [
            'motohawk',
            'motohawk_use_round',
            'padding_bit_order',
            'vehicle',
            'open_actuator',
            'floating_point',
            'floating_point_16',
            'floating_point_use_float',
            'no_signals',
            'choices',
            'multiplex',
            'multiplex_2',
            'signed',
            ('CamelCaseEmpty', 'camel_case_empty'),
            'abs'
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            for database in databases:
                if isinstance(database, tuple):
                    database, basename = database
                else:
                    basename = database

                database_path = f'tests/files/dbc/{database}.dbc'
                argv = [
                    'cantools',
                    'generate_c_source',
                    database_path,
                    '-o',
                    str(tmpdir),
                ]
                use_float = database == 'floating_point_use_float'
                use_round = database == 'motohawk_use_round'

                if use_float:
                    argv.append('--use-float')
                if use_round:
                    argv.append('--use-round')

                with patch('sys.argv', argv), warnings.catch_warnings(record=True) as w:
                    # Override outer warning filters (e.g., pytest -W error or -W ignore)
                    # so expected warnings are always recorded instead of raised or dropped.
                    warnings.simplefilter('always')
                    cantools._main()

                    if use_float:
                        assert str(w[-1].message) == (
                            "User selected `--use-float`, but database contains "
                            "signal with data type `double`: \"Message1::Signal1\"")

                database_h = basename + '.h'
                database_c = basename + '.c'
                fuzzer_c = basename + '_fuzzer.c'
                fuzzer_mk = basename + '_fuzzer.mk'

                self.assert_c_source_matches_database(
                    database_path,
                    tmpdir,
                    basename,
                    use_float=use_float,
                    use_round=use_round)
                self.assertFalse((tmpdir / fuzzer_c).exists())
                self.assertFalse((tmpdir / fuzzer_mk).exists())

                if database in ('motohawk', 'motohawk_use_round'):
                    header_text = (tmpdir / database_h).read_text(
                        encoding='utf-8')
                    source_text = (tmpdir / database_c).read_text(
                        encoding='utf-8')
                    defines = _parse_c_defines(header_text)
                    upper_basename = basename.upper()
                    self.assertEqual(
                        {
                            name: value
                            for name, value in defines.items()
                            if name.endswith('_CHOICE')
                        },
                        {
                            f'{upper_basename}_EXAMPLE_MESSAGE_ENABLE_'
                            'DISABLED_CHOICE': '(0u)',
                            f'{upper_basename}_EXAMPLE_MESSAGE_ENABLE_'
                            'ENABLED_CHOICE': '(1u)',
                        })
                    header_functions = _parse_c_functions(header_text, ';')
                    self.assertIn(
                        _normalize_c_signature(
                            'uint8_t',
                            f'{basename}_example_message_enable_encode',
                            'uint8_t value'),
                        header_functions.values())
                    source_bodies = _parse_c_function_bodies(source_text)
                    self.assertEqual(
                        source_bodies[
                            f'{basename}_example_message_pack'][0],
                        _normalize_c_signature(
                            'int',
                            f'{basename}_example_message_pack',
                            'uint8_t *dst_p, '
                            f'const struct {basename}_example_message_t '
                            '*src_p, size_t size'))
                    average_body = source_bodies[
                        f'{basename}_example_message_average_radius_encode'
                    ][1]
                    temperature_body = source_bodies[
                        f'{basename}_example_message_temperature_encode'][1]

                    self.assertRegex(
                        source_bodies['cantools_unsigned_from_double'][1],
                        r'\breturn\s*\(\s*uint64_t\s*\)\s*value\s*;')
                    self.assertRegex(
                        source_bodies['cantools_signed_from_double'][1],
                        r'\breturn\s*\(\s*int64_t\s*\)\s*value\s*;')

                    if use_round:
                        self.assertRegex(
                            average_body,
                            r'cantools_unsigned_from_double\s*\(\s*'
                            r'round\s*\(\s*value\s*/\s*0\.1\s*\)\s*,\s*'
                            r'63ull\s*\)')
                        self.assertRegex(
                            temperature_body,
                            r'cantools_signed_from_double\s*\(\s*'
                            r'round\s*\(\s*\(\s*value\s*-\s*250\.0\s*\)\s*'
                            r'/\s*0\.01\s*\)\s*,\s*-2048ll\s*,\s*2047ll\s*\)')
                    else:
                        self.assertRegex(
                            average_body,
                            r'cantools_unsigned_from_double\s*\(\s*'
                            r'value\s*/\s*0\.1\s*,\s*63ull\s*\)')
                        self.assertRegex(
                            temperature_body,
                            r'cantools_signed_from_double\s*\(\s*'
                            r'\(\s*value\s*-\s*250\.0\s*\)\s*/\s*0\.01\s*,'
                            r'\s*-2048ll\s*,\s*2047ll\s*\)')
                        self.assertNotRegex(
                            average_body, r'\broundf?\s*\(')
                        self.assertNotRegex(
                            temperature_body, r'\broundf?\s*\(')
                elif database == 'choices':
                    defines = _parse_c_defines(
                        (tmpdir / database_h).read_text(encoding='utf-8'))
                    self.assertEqual(
                        {
                            name: value
                            for name, value in defines.items()
                            if name.endswith('_CHOICE')
                        },
                        {
                            'CHOICES_FOO_FOO_A_NEGATIVE_VALUE_CHOICE': '(-5)',
                            'CHOICES_FOO_FOO_WITH_SPACE_CHOICE': '(0)',
                            'CHOICES_FOO_FOO________CHOICE': '(1)',
                            'CHOICES_FOO_FOO_UNUSED_2__CHOICE': '(2)',
                            'CHOICES_FOO_FOO_UNUSED_3_CHOICE': '(3)',
                            'CHOICES_FOO_FOO_UNUSED_2_CHOICE': '(4)',
                            'CHOICES_FOO_FOO_RESERVED_5_CHOICE': '(5)',
                            'CHOICES_FOO_FOO_RESERVED_6_CHOICE': '(6)',
                        })

    def test_generate_c_source_exact_integers(self):
        # Include both sides of the former 24- and 53-bit cutoffs.
        signals = {
            'sample_delta': 'int8_t',
            'sample_value': 'uint32_t',
            'sample_index': 'uint32_t',
            'timestamp_time': 'uint64_t',
            'sequence_number': 'uint64_t',
            'position_ticks': 'int64_t',
            'counter_count': 'uint64_t',
        }
        for options, legacy_type in [
            ([], None),
            (['--use-float'], None),
            (['--no-exact-integers'], 'double'),
            (['--use-float', '--no-exact-integers'], 'float'),
        ]:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as tmpdir:
                argv = ['cantools', 'generate_c_source', *options, '-o', tmpdir,
                        'tests/files/dbc/exact_integers.dbc']
                with patch('sys.argv', argv):
                    cantools._main()

                header = (Path(tmpdir) / 'exact_integers.h').read_text()
                for signal, raw_type in signals.items():
                    name = f'exact_integers_{signal}'
                    physical_type = legacy_type or raw_type
                    self.assertIn(f'{raw_type} {name}_encode({physical_type} value);', header)
                    self.assertIn(f'{physical_type} {name}_decode({raw_type} value);', header)
                    self.assertIn(f'{name}_is_in_phys_range({physical_type} value);', header)

    def test_generate_c_source_receiver_fallback(self):
        signals = [
            cantools.database.Signal('Data', 0, 8),
            cantools.database.Signal('Other', 8, 8, receivers=['OtherNode']),
        ]
        message = cantools.database.Message(42, 'Diag', 2, signals, receivers=['RX'])
        database = cantools.database.Database(messages=[message])
        header, source, _, _ = generate(
            database, 'bus', 'bus.h', 'bus.c', 'fuzzer.c', node_name='RX')
        self.assertIn('dst_p->data =', source)
        self.assertNotIn('dst_p->other =', source)
        for code in (header, source):
            self.assertIn('bus_diag_data_decode(', code)
            self.assertNotIn('bus_diag_other_decode(', code)

    def test_generate_c_source_message_receiver_mux(self):
        for receivers in (['Other'], []):
            with self.subTest(receivers=receivers):
                signals = [
                    cantools.database.Signal('Mux', 0, 8, is_multiplexer=True, receivers=['Other']),
                    cantools.database.Signal('Data', 8, 8, multiplexer_signal='Mux',
                                             multiplexer_ids=[1], receivers=receivers),
                ]
                message = cantools.database.Message(42, 'Diag', 2, signals, receivers=['RX'])
                database = cantools.database.Database(messages=[message])
                _, source, _, _ = generate(
                    database, 'bus', 'bus.h', 'bus.c', 'fuzzer.c', node_name='RX')
                self.assertIn('bus_diag_unpack(', source)
                self.assertEqual('dst_p->mux =' in source, not receivers)
                self.assertEqual('dst_p->data =' in source, not receivers)

    def test_generate_c_source_message_receiver(self):
        message = cantools.database.Message(42, 'Diag', 8, [], receivers=['RX'])
        database = cantools.database.Database(messages=[message])
        for node in ('RX', 'Other'):
            with self.subTest(node=node):
                header, source, _, _ = generate(
                    database, 'bus', 'bus.h', 'bus.c', 'fuzzer.c', node_name=node)
                self.assertEqual('BUS_DIAG_FRAME_ID' in header, node == 'RX')
                for code in (header, source):
                    self.assertEqual('bus_diag_unpack(' in code, node == 'RX')
                    self.assertNotIn('bus_diag_pack(', code)

    def test_generate_c_source_comment_delimiters(self):
        database = cantools.database.load_file('tests/files/dbc/motohawk.dbc')
        message = database.get_message_by_name('ExampleMessage')
        message.comment = 'Message /* nested */ and */ at end\nMore /*/ text'
        message.get_signal_by_name('Enable').comment = (
            'Signal */ followed by /* and an overlapping /*/ sequence')

        for bit_fields in (False, True):
            for floating_point_numbers in (False, True):
                with self.subTest(bit_fields=bit_fields,
                                  floating_point_numbers=floating_point_numbers):
                    header, _, _, _ = generate(
                        database, 'comment_delimiters', 'comment_delimiters.h',
                        'comment_delimiters.c', 'comment_delimiters_fuzzer.c',
                        bit_fields=bit_fields,
                        floating_point_numbers=floating_point_numbers)

                    self.assertIn('Message / * nested * / and * / at end', header)
                    self.assertIn('More / * / text', header)
                    self.assertIn('Signal * / followed by / *', header)
                    self.assertIn('overlapping / * / sequence', header)

    def test_generate_c_source_non_ascii_comments(self):
        """The generated files are UTF-8, whatever the locale encoding is.

        """
        comment = 'Accélération in m/s², gap in µm, モータ温度'
        dbc = (
            'VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: N\n\n'
            'BO_ 1 M: 8 N\n'
            ' SG_ S : 0|16@1+ (0.1,0) [0|100] "°C" N\n\n'
            f'CM_ SG_ 1 S "{comment}";\n')

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)
            infile = tmpdir / 'non_ascii.dbc'
            infile.write_text(dbc, encoding='utf-8')

            argv = [
                'cantools',
                'generate_c_source',
                '-e', 'utf-8',
                '--generate-fuzzer',
                '-o', str(tmpdir),
                str(infile),
            ]

            with patch('sys.argv', argv):
                cantools._main()

            header = (tmpdir / 'non_ascii.h').read_text(encoding='utf-8')
            self.assertIn(comment, header)
            self.assertIn('(0..100 °C)', header)

    def test_generate_c_source_c_keyword_signal_names(self):
        database = cantools.database.load_file(
            'tests/files/dbc/c_keyword_signal_names.dbc')
        header, source, _, _ = generate(database, 'kw', 'kw.h', 'kw.c',
                                        'kw_fuzzer.c')

        # Struct members that are C keywords get a trailing underscore.
        self.assertIn('uint8_t switch_;', header)
        self.assertIn('uint8_t default_;', header)
        self.assertIn('uint8_t auto_;', header)
        self.assertIn('int16_t return_;', header)
        self.assertIn('uint8_t bool_;', header)
        self.assertIn('switch (src_p->switch_) {', source)
        self.assertIn('switch (dst_p->switch_) {', source)
        self.assertIn('msg_p->auto_ = 3;', source)

        # A pack or unpack variable named after a parameter gets one
        # too; the struct member keeps its name.
        self.assertIn('int8_t size;', header)
        self.assertIn('uint8_t size_;', source)
        self.assertIn('size_ = (uint8_t)src_p->size;', source)
        self.assertIn('dst_p->size = (int8_t)size_;', source)
        self.assertIn('if (size < 8u) {', source)
        self.assertIn('float float_;', header)
        self.assertIn('float dst_p;', header)
        self.assertIn('memcpy(&dst_p_, &src_p->dst_p, sizeof(dst_p_));', source)
        self.assertIn('memcpy(&dst_p->float_, &float_, sizeof(dst_p->float_));',
                      source)

        # An escaped name skips the names of the other signals.
        self.assertIn('uint8_t static__;', header)
        self.assertIn('uint8_t static_;', header)
        self.assertIn('int8_t size_;', header)
        self.assertIn('uint8_t size__;', source)
        self.assertIn('size__ = (uint8_t)src_p->size;', source)
        self.assertIn('size_ = (uint8_t)src_p->size_;', source)
        self.assertIn('dst_p->size = (int8_t)size__;', source)

        # Function and macro names keep the plain signal name.
        self.assertIn('uint8_t kw_frame_default_encode(uint8_t value);', header)
        self.assertIn('int16_t kw_frame_return_encode(int16_t value);', header)
        self.assertIn('#define KW_FRAME_SWITCH_NAME "Switch"', header)

    def test_generate_c_source_no_signal_encode_decode(self):
        databases = [
            'motohawk',
            'open_actuator'
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            for database in databases:
                database_path = f'tests/files/dbc/{database}.dbc'
                argv = [
                    'cantools',
                    'generate_c_source',
                    '--no-floating-point-numbers',
                    database_path,
                    '-o',
                    str(tmpdir),
                ]

                with patch('sys.argv', argv):
                    cantools._main()

                self.assert_c_source_matches_database(
                    database_path,
                    tmpdir,
                    database,
                    floating_point_numbers=False)

    def test_generate_c_source_sender_node_no_signal_encode_decode(self):
        databases = [
            'motohawk',
            'open_actuator'
        ]
        nodes = [
            'PCM1',
            'Actuator'
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            for database, node in zip(databases, nodes, strict=True):
                database_path = f'tests/files/dbc/{database}.dbc'
                argv = [
                    'cantools',
                    'generate_c_source',
                    '--no-floating-point-numbers',
                    '--node', node,
                    database_path,
                    '-o',
                    str(tmpdir),
                ]

                with patch('sys.argv', argv):
                    cantools._main()

                self.assert_c_source_matches_database(
                    database_path,
                    tmpdir,
                    database,
                    floating_point_numbers=False,
                    node_name=node)

    def test_generate_c_source_database_name(self):
        databases = [
            'motohawk',
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            for database in databases:
                database_path = f'tests/files/dbc/{database}.dbc'
                argv = [
                    'cantools',
                    'generate_c_source',
                    '--database-name', 'my_database_name',
                    database_path,
                    '-o',
                    str(tmpdir),
                ]

                with patch('sys.argv', argv):
                    cantools._main()

                self.assert_c_source_matches_database(database_path,
                                                      tmpdir,
                                                      'my_database_name')

    def test_generate_c_source_working_directory(self):
        database = 'motohawk'
        database_path = Path(f'tests/files/dbc/{database}.dbc').resolve()
        argv = [
            'cantools',
            'generate_c_source',
            str(database_path)
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            with contextlib.chdir(tmpdir):
                with patch('sys.argv', argv):
                    cantools._main()

                self.assert_c_source_matches_database(database_path,
                                                      Path('.'),
                                                      database)

    def test_generate_c_source_bit_fields(self):
        databases = [
            'motohawk',
            'floating_point',
            'signed'
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            for database in databases:
                database_path = f'tests/files/dbc/{database}.dbc'
                basename = f'{database}_bit_fields'
                argv = [
                    'cantools',
                    'generate_c_source',
                    '--bit-fields',
                    '--database-name', basename,
                    database_path,
                    '-o',
                    str(tmpdir),
                ]

                with patch('sys.argv', argv):
                    cantools._main()

                self.assert_c_source_matches_database(database_path,
                                                      tmpdir,
                                                      basename,
                                                      bit_fields=True)

    def test_generate_c_source_sender_node(self):
        databases = [
            'motohawk',
            'open_actuator'
        ]
        nodes = [
            'PCM1',
            'Actuator'
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            for database, node in zip(databases, nodes, strict=True):
                database_path = f'tests/files/dbc/{database}.dbc'
                argv = [
                    'cantools',
                    'generate_c_source',
                    '--node', node,
                    database_path,
                    '-o',
                    str(tmpdir),
                ]

                with patch('sys.argv', argv):
                    cantools._main()

                self.assert_c_source_matches_database(database_path,
                                                      tmpdir,
                                                      database,
                                                      node_name=node)

    def test_generate_c_source_generate_fuzzer(self):
        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)
            database_path = 'tests/files/dbc/multiplex_2.dbc'
            argv = [
                'cantools',
                'generate_c_source',
                '--generate-fuzzer',
                database_path,
                '-o',
                str(tmpdir),
            ]

            fuzzer_c = 'multiplex_2_fuzzer.c'
            fuzzer_mk = 'multiplex_2_fuzzer.mk'

            with patch('sys.argv', argv):
                cantools._main()

            self.assert_c_source_matches_database(database_path,
                                                  tmpdir,
                                                  'multiplex_2')

            fuzzer_source = (tmpdir / fuzzer_c).read_text(encoding='utf-8')
            fuzzer_makefile = (tmpdir / fuzzer_mk).read_text(encoding='utf-8')
            fuzzer_functions = _parse_c_function_bodies(fuzzer_source)
            fuzzer_directives = _c_preprocessor_directives(fuzzer_source)
            database = cantools.database.load_file(database_path)

            self.assertIn('#include "multiplex_2.h"', fuzzer_directives)

            self.assertIn('LLVMFuzzerTestOneInput', fuzzer_functions)
            entry_signature, entry_body = fuzzer_functions[
                'LLVMFuzzerTestOneInput']
            self.assertEqual(
                entry_signature,
                _normalize_c_signature(
                    'int',
                    'LLVMFuzzerTestOneInput',
                    'const uint8_t *data_p, size_t size'))
            self.assertRegex(entry_body,
                             _return_statement_pattern('0'))

            for message in database.messages:
                message_name = camel_to_snake_case(message.name)
                test_name = f'test_multiplex_2_{message_name}'
                prefix = f'multiplex_2_{message_name}'
                self.assertIn(test_name, fuzzer_functions)
                test_signature, body = fuzzer_functions[test_name]
                self.assertEqual(
                    test_signature,
                    _normalize_c_signature(
                        'static void',
                        test_name,
                        'const uint8_t *packed_p, size_t size'))
                self.assertRegex(
                    entry_body,
                    rf'\b{test_name}\s*\(\s*data_p\s*,\s*size\s*\)\s*;')
                self.assertRegex(
                    body,
                    rf'\bstruct\s+{prefix}_t\s+unpacked\s*;')
                self.assertRegex(
                    body,
                    rf'\bstruct\s+{prefix}_t\s+unpacked2\s*;')
                self.assertRegex(
                    body,
                    rf'\b{prefix}_unpack\s*\(\s*&\s*unpacked\s*,\s*'
                    r'packed_p\s*,\s*size\s*\)')
                self.assertRegex(
                    body,
                    rf'\b{prefix}_pack\s*\(\s*&\s*packed\s*\[\s*0\s*\]\s*,'
                    r'\s*&\s*unpacked\s*,\s*sizeof\s*\(\s*packed\s*\)\s*\)')
                self.assertRegex(
                    body,
                    rf'\b{prefix}_unpack\s*\(\s*&\s*unpacked2\s*,\s*'
                    r'&\s*packed\s*\[\s*0\s*\]\s*,\s*res\s*\)')
                self.assertRegex(
                    body,
                    rf'\b{prefix}_pack\s*\(\s*&\s*packed2\s*\[\s*0\s*\]'
                    r'\s*,\s*&\s*unpacked\s*,\s*sizeof\s*\(\s*packed2'
                    r'\s*\)\s*\)')
                self.assertRegex(
                    body,
                    r'\bassert_first_pack\s*\(\s*res\s*\)')
                self.assertRegex(
                    body,
                    r'\bassert_second_unpack\s*\(\s*res2\s*\)')
                self.assertRegex(
                    body,
                    r'\bassert_second_unpack_data\s*\(\s*&\s*unpacked\s*,'
                    r'\s*&\s*unpacked2\s*,\s*sizeof\s*\(\s*unpacked'
                    r'\s*\)\s*\)')
                self.assertRegex(
                    body,
                    r'\bassert_second_pack\s*\(\s*res\s*,\s*res2\s*\)')
                self.assertRegex(
                    body,
                    r'\bassert_second_pack_data\s*\(\s*&\s*packed\s*'
                    r'\[\s*0\s*\]\s*,\s*&\s*packed2\s*\[\s*0\s*\]\s*,\s*'
                    r'res\s*\)')

            makefile_variables, makefile_recipes = _parse_makefile(
                fuzzer_makefile)
            self.assertEqual(makefile_variables.get('CC'), 'clang')
            self.assertTrue(makefile_variables.get('EXE', '').strip())
            self.assertEqual(
                makefile_variables.get('C_SOURCES'),
                'multiplex_2.c multiplex_2_fuzzer.c')
            cflags = makefile_variables.get('CFLAGS', '').split()
            self.assertIn('-g', cflags)
            self.assertIn('-fsanitize=address,fuzzer', cflags)
            self.assertIn('-fsanitize=signed-integer-overflow', cflags)
            self.assertIn('-fno-sanitize-recover=all', cflags)
            compile_pattern = re.compile(
                r'^\$\(CC\)\s+\$\(CFLAGS\)\s+\$\(C_SOURCES\)\s+-o\s*'
                r'"?\$\(EXE\)"?$')
            self.assertTrue(
                any(compile_pattern.fullmatch(command)
                    for command in makefile_recipes.get('all', [])),
                makefile_recipes.get('all', []))
            expected_test_names = {
                f'test_multiplex_2_{camel_to_snake_case(message.name)}'
                for message in database.messages
            }
            required_functions = {
                'LLVMFuzzerTestOneInput',
                'assert_first_pack',
                'assert_second_unpack',
                'assert_second_unpack_data',
                'assert_second_pack',
                'assert_second_pack_data',
                *expected_test_names,
            }
            self.assertTrue(required_functions <= set(fuzzer_functions))
            actual_test_names = {
                name for name in fuzzer_functions
                if name.startswith('test_multiplex_2_')
            }
            self.assertEqual(actual_test_names, expected_test_names)
            self.assertRegex(
                fuzzer_functions['assert_first_pack'][1],
                r'\bif\s*\(\s*res\s*<\s*0\s*\).*__builtin_trap')
            self.assertRegex(
                fuzzer_functions['assert_second_unpack'][1],
                r'\bif\s*\(\s*res\s*<\s*0\s*\).*__builtin_trap')
            self.assertRegex(
                fuzzer_functions['assert_second_unpack_data'][1],
                r'\bif\s*\(\s*memcmp\s*\(\s*unpacked_p\s*,\s*unpacked2_p'
                r'\s*,\s*size\s*\)\s*!=\s*0\s*\).*__builtin_trap')
            self.assertRegex(
                fuzzer_functions['assert_second_pack'][1],
                r'\bif\s*\(\s*res\s*!=\s*res2\s*\).*__builtin_trap')
            self.assertRegex(
                fuzzer_functions['assert_second_pack_data'][1],
                r'\bif\s*\(\s*memcmp\s*\(\s*packed_p\s*,\s*packed2_p'
                r'\s*,\s*size\s*\)\s*!=\s*0\s*\).*__builtin_trap')

    def test_generate_c_source_sym(self):
        databases = [
            ('min-max-only-6.0', 'min_max_only_6_0'),
            ('letter-terminated-can-id-6.0', 'letter_terminated_can_id_6_0')
        ]

        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            for database, basename in databases:
                database_path = f'tests/files/sym/{database}.sym'
                argv = [
                    'cantools',
                    'generate_c_source',
                    database_path,
                    '-o',
                    str(tmpdir),
                ]

                fuzzer_c = basename + '_fuzzer.c'
                fuzzer_mk = basename + '_fuzzer.mk'

                with patch('sys.argv', argv):
                    cantools._main()

                self.assert_c_source_matches_database(database_path,
                                                      tmpdir,
                                                      basename)
                self.assertFalse((tmpdir / fuzzer_c).exists())
                self.assertFalse((tmpdir / fuzzer_mk).exists())

    def test_generate_c_source_initial_value_scaled_to_zero(self):
        """
        Test that a raw initial value is kept if its scaled value is zero.
        """
        database = cantools.database.load_string(
            'VERSION ""\n'
            'BU_: Node\n'
            'BO_ 1 Climate: 3 Node\n'
            ' SG_ Inside : 0|8@1+ (1,-40) [-40|215] "degC" Node\n'
            ' SG_ Outside : 8|8@1+ (0.5,-40) [-40|87.5] "degC" Node\n'
            ' SG_ Fan : 16|8@1+ (1,0) [0|255] "%" Node\n'
            'BA_DEF_ SG_ "GenSigStartValue" INT 0 255;\n'
            'BA_DEF_DEF_ "GenSigStartValue" 0;\n'
            'BA_ "GenSigStartValue" SG_ 1 Inside 40;\n'
            'BA_ "GenSigStartValue" SG_ 1 Outside 82;\n'
            'BA_ "GenSigStartValue" SG_ 1 Fan 0;\n',
            database_format='dbc')
        inside, outside, _ = database.get_message_by_name('Climate').signals
        self.assertEqual((inside.raw_initial, inside.initial), (40, 0))
        self.assertEqual((outside.raw_initial, outside.initial), (82, 1))

        _, source, _, _ = generate(database, 'db', 'db.h', 'db.c', 'db_fuzzer.c')

        self.assertIn(
            '    memset(msg_p, 0, sizeof(struct db_climate_t));\n'
            '    msg_p->inside = 40;\n'
            '    msg_p->outside = 82;\n'
            '\n'
            '    return 0;\n',
            source
        )

    def test_generate_c_source_is_in_phys_range(self):
        """
        Test that is_in_phys_range() is generated correctly for signals with min/max bounds.
        """
        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            argv = [
                'cantools',
                'generate_c_source',
                'tests/files/dbc/is_in_phys_range.dbc',
                '-o',
                str(tmpdir),
            ]

            with patch('sys.argv', argv):
                cantools._main()

            c_content = (tmpdir / 'is_in_phys_range.c').read_text()
            h_content = (tmpdir / 'is_in_phys_range.h').read_text()

            # declaration in .h
            self.assertIn(
                'bool is_in_phys_range_test_message_signal_with_both_is_in_phys_range(uint8_t value);',
                h_content
            )

            # The unsigned argument already enforces the lower bound of zero.
            self.assertIn(
                'bool is_in_phys_range_test_message_signal_with_both_is_in_phys_range(uint8_t value)\n'
                '{\n'
                '    return (value <= 100u);\n'
                '}',
                c_content
            )

            # signal with scale/offset — limits in physical domain, not raw
            self.assertIn(
                'bool is_in_phys_range_sensor_message_temp_is_in_phys_range(double value)\n'
                '{\n'
                '    return ((value >= -40.0) && (value <= 87.5));\n'
                '}',
                c_content
            )

            # signal with no bounds — must generate true and suppress unused parameter warning
            self.assertIn(
                'bool is_in_phys_range_test_message_signal_no_bounds_is_in_phys_range(uint8_t value)\n'
                '{\n'
                '    (void)value;\n\n'
                '    return (true);\n'
                '}',
                c_content
            )

    def test_generate_c_source_is_in_range_negative_scaling(self):
        """
        Test that a negative factor does not swap the raw range limits.
        """
        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            argv = [
                'cantools',
                'generate_c_source',
                'tests/files/dbc/issue_636_negative_scaling.dbc',
                '-o',
                str(tmpdir),
            ]

            with patch('sys.argv', argv):
                cantools._main()

            c_content = (tmpdir / 'issue_636_negative_scaling.c').read_text()
            h_content = (tmpdir / 'issue_636_negative_scaling.h').read_text()

            self.assertIn(
                'bool issue_636_negative_scaling_example_message_temperature_is_in_range(uint16_t value)\n'
                '{\n'
                '    return (value <= 3000u);\n'
                '}',
                c_content
            )
            self.assertIn('* Range: 0..3000 (4070..4100 degK)', h_content)

    def test_generate_c_source_is_in_range_negative_scaling_one_limit(self):
        """
        Test that a negative factor turns a single limit into the opposite raw limit.
        """
        database = cantools.database.load_string(
            '<NetworkDefinition xmlns="http://kayak.2codeornot2code.org/1.0">'
            '<Bus name="Bus">'
            '<Message id="0x1" name="Message" length="2">'
            '<Signal name="only_max" offset="0" length="8">'
            '<Value slope="-1" intercept="100" max="80"/>'
            '</Signal>'
            '<Signal name="only_min" offset="8" length="8">'
            '<Value slope="-1" intercept="100" min="80"/>'
            '</Signal>'
            '</Message>'
            '</Bus>'
            '</NetworkDefinition>',
            database_format='kcd')

        header, source, _, _ = generate(database, 'db', 'db.h', 'db.c', 'db_fuzzer.c')

        self.assertIn(
            'bool db_message_only_max_is_in_range(uint8_t value)\n'
            '{\n'
            '    return (value >= 20u);\n'
            '}',
            source
        )
        self.assertIn(
            'bool db_message_only_min_is_in_range(uint8_t value)\n'
            '{\n'
            '    return (value <= 20u);\n'
            '}',
            source
        )
        self.assertIn('* Range: 20.. (..80 -)', header)
        self.assertIn('* Range: ..20 (80.. -)', header)

    def test_generate_c_source_is_in_range_unreachable_limit(self):
        """
        Test that a single limit outside the raw range rejects every value.
        """
        database = cantools.database.load_string(
            '<NetworkDefinition xmlns="http://kayak.2codeornot2code.org/1.0">'
            '<Bus name="Bus">'
            '<Message id="0x1" name="Message" length="2">'
            '<Signal name="above" offset="0" length="6">'
            '<Value slope="-1" intercept="100" max="20"/>'
            '</Signal>'
            '<Signal name="below" offset="8" length="6">'
            '<Value slope="-1" intercept="100" min="150"/>'
            '</Signal>'
            '</Message>'
            '</Bus>'
            '</NetworkDefinition>',
            database_format='kcd')

        header, source, _, _ = generate(database, 'db', 'db.h', 'db.c', 'db_fuzzer.c')

        for name in ['above', 'below']:
            self.assertIn(
                f'bool db_message_{name}_is_in_range(uint8_t value)\n'
                '{\n'
                '    (void)value;\n'
                '\n'
                '    return (false);\n'
                '}',
                source
            )

        self.assertIn('* Range: 80.. (..20 -)', header)
        self.assertIn('* Range: ..-50 (150.. -)', header)

    def test_generate_c_source_is_in_phys_range_use_float(self):
        """Check float literals for scaled and legacy unscaled signals."""
        with tempfile.TemporaryDirectory() as _tmpdir:
            tmpdir = Path(_tmpdir)

            argv = [
                'cantools',
                'generate_c_source',
                '--use-float',
                '--no-exact-integers',
                'tests/files/dbc/is_in_phys_range.dbc',
                '-o',
                str(tmpdir),
            ]

            with patch('sys.argv', argv):
                cantools._main()

            c_content = (tmpdir / 'is_in_phys_range.c').read_text()
            h_content = (tmpdir / 'is_in_phys_range.h').read_text()

            # declaration uses float in .h
            self.assertIn(
                'bool is_in_phys_range_test_message_signal_with_both_is_in_phys_range(float value);',
                h_content
            )

            # float literals with f suffix
            self.assertIn(
                'bool is_in_phys_range_test_message_signal_with_both_is_in_phys_range(float value)\n'
                '{\n'
                '    return ((value >= 0.0f) && (value <= 100.0f));\n'
                '}',
                c_content
            )

            # scale/offset signal also uses float literals
            self.assertIn(
                'bool is_in_phys_range_sensor_message_temp_is_in_phys_range(float value)\n'
                '{\n'
                '    return ((value >= -40.0f) && (value <= 87.5f));\n'
                '}',
                c_content
            )

if __name__ == '__main__':
    unittest.main()
