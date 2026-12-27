__all__ = ["Error", "__author__", "__version__", "database", "j1939", "logreader", "tester"]

import argparse
import codecs
import importlib
import io
import logging
import os
import pathlib
import re
import sys
import types
import warnings
from importlib.metadata import PackageNotFoundError, version

from . import database, j1939, logreader, tester
from .errors import Error

__author__ = 'Erik Moqvist'

try:
    __version__ = version("cantools")
except PackageNotFoundError:
    # package is not installed
    pass


class _DeprecatedModule(types.ModuleType):
    def __getattr__(self, name):
        warnings.warn(
            "'cantools.db' is deprecated. Please use 'cantools.database' instead.",
            DeprecationWarning,
            stacklevel=2
        )
        return getattr(database, name)

    def __dir__(self):
        return dir(database)

# Replace `db` with a deprecation proxy
db = _DeprecatedModule("cantools.db")


class _ErrorSubparser:
    def __init__(self, subparser_name, error_message):
        self.subparser_name = subparser_name
        self.error_message = error_message

    def add_subparser(self, subparser_list):
        err_parser = \
            subparser_list.add_parser(self.subparser_name,
                                      description = self.error_message)
        err_parser.add_argument("args", nargs="*")

        err_parser.set_defaults(func=self._print_error)

    def _print_error(self, args):
        raise ImportError(self.error_message)

def _load_subparser(subparser_name, subparsers):
    """Load a subparser for a CLI command in a safe manner.

    i.e., if the subparser cannot be loaded due to an import error or
    similar, no exception is raised if another command was invoked on
    the CLI."""

    try:
        result = importlib.import_module(f'.subparsers.{subparser_name}',
                                         package='cantools')
        result.add_subparser(subparsers)

    except ImportError as e:
        result = _ErrorSubparser(subparser_name,
                                 f'Command "{subparser_name}" is unavailable: "{e}"')
        result.add_subparser(subparsers)

# If stdin uses the error handler "surrogateescape", a byte which cannot
# be decoded (0x80 to 0xFF) is read as one of the characters U+DC80 to
# U+DCFF. These are lone surrogates, normal text does not have them.
#
# This pattern matches either only such characters (group 1), or only
# other ones.
_SAME_KIND_RE = re.compile('([\udc80-\udcff]+)|[^\udc80-\udcff]+')

def _escape_unencodable(error):
    """Codec error handler for stdout.

    Bytes of stdin which could not be decoded are written back
    unchanged ("surrogateescape"), any other character which the
    encoding does not have is escaped ("backslashreplace")."""

    # The codec reports a whole run of characters which it cannot encode
    # at once. If the run contains both kinds of characters, e.g.
    # "\udcfcµ", none of Python's handlers is right for all of it:
    # "surrogateescape" fails because of the "µ", and "backslashreplace"
    # would also escape the undecodable byte.
    #
    # So only handle the beginning of the run, up to the first character
    # of the other kind. An error handler returns a replacement and the
    # position where the codec shall continue. Python's handlers take
    # this position from the end of the error, so give them an error
    # which ends there. The codec then calls this function again for the
    # rest of the run.
    same_kind = _SAME_KIND_RE.match(error.object, error.start, error.end)
    handler = 'surrogateescape' if same_kind.group(1) else 'backslashreplace'

    return codecs.lookup_error(handler)(
        UnicodeEncodeError(error.encoding,
                           error.object,
                           error.start,
                           same_kind.end(),
                           error.reason))

def _main():
    parser = argparse.ArgumentParser(
        prog='cantools',
        description='Various CAN utilities.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument('-d', '--debug', action='store_true')
    parser.add_argument('--version',
                        action='version',
                        version=__version__,
                        help='Print version information and exit.')

    subparsers = parser.add_subparsers(title='subcommands',
                                       dest='subcommand',
                                       required=True)


    # load all subparses which have a source file in the cantools
    # module's 'subparsers' sub-directory
    subparsers_dir = pathlib.Path(__file__).parent / 'subparsers'
    for cur_file_name in os.listdir(subparsers_dir):
        if cur_file_name.startswith('__'):
            continue

        if cur_file_name.endswith('.py'):
            subparser_name = cur_file_name[:-3]
            _load_subparser(subparser_name, subparsers)
        elif (subparsers_dir / cur_file_name / "__init__.py").is_file():
            subparser_name = cur_file_name
            _load_subparser(subparser_name, subparsers)

    args = parser.parse_args()

    # Units, comments and choices may contain characters which the
    # encoding of a redirected output does not have, e.g. the "µ" on a
    # Japanese Windows. Escape these instead of aborting half way.
    # "strict" and "surrogateescape" are Python's defaults, any other
    # error handler was chosen by the user.
    if isinstance(sys.stdout, io.TextIOWrapper):
        if sys.stdout.errors == 'strict':
            sys.stdout.reconfigure(errors='backslashreplace')
        elif sys.stdout.errors == 'surrogateescape':
            # "decode" prints all lines of its input, and with
            # "surrogateescape" undecodable bytes come out unchanged.
            # "backslashreplace" would escape them. Use our own handler,
            # which keeps these bytes and escapes everything else.
            codecs.register_error('cantools.escape', _escape_unencodable)
            sys.stdout.reconfigure(errors='cantools.escape')

    if args.debug:
        logging.basicConfig(level=logging.DEBUG)
        args.func(args)
    else:
        try:
            args.func(args)
        except BaseException as e:
            sys.exit('error: ' + str(e))
