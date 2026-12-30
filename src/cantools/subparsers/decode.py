import argparse
import logging
import sys

from argparse_addons import Integer  # type: ignore

from .. import database, logreader
from .__utils__ import format_message_by_frame_id

logging.basicConfig(level=logging.WARNING)

def _parse_bus(value: str) -> tuple[str, str]:
    """Parse a ``CHANNEL:DATABASE`` ``--bus`` option value into a
    ``(channel, filename)`` tuple.
    """
    channel, _, filename = value.partition(':')

    if not channel or not filename:
        raise argparse.ArgumentTypeError(
            f"Expected CHANNEL:DATABASE, but got '{value}'")

    return channel, filename


def _load_database(
    filename: str,
    args: argparse.Namespace,
    loaded_databases: dict[str, database.can.Database],
) -> database.can.Database:
    """Load a CAN database from ``filename`` using CLI options in ``args``,
    reusing an already-loaded instance from ``loaded_databases`` when
    present.
    """
    if filename in loaded_databases:
        return loaded_databases[filename]

    dbase = database.load_file(filename,
                               encoding=args.encoding,
                               frame_id_mask=args.frame_id_mask,
                               prune_choices=args.prune,
                               strict=not args.no_strict)

    if not isinstance(dbase, database.can.Database):
        raise TypeError(f"Database '{filename}' is not a CAN database")

    loaded_databases[filename] = dbase

    return dbase


def _do_decode(args: argparse.Namespace) -> None:
    if args.database is None and not args.bus:
        raise ValueError('A database or at least one --bus option is required')

    bus_filenames: dict[str, str] = {}

    for channel, filename in args.bus or []:
        if channel in bus_filenames:
            raise ValueError(f"Channel '{channel}' is defined more than once")

        bus_filenames[channel] = filename

    loaded_databases: dict[str, database.can.Database] = {}
    default_dbase = None

    if args.database is not None:
        default_dbase = _load_database(args.database, args, loaded_databases)

    bus_databases = {
        channel: _load_database(filename, args, loaded_databases)
        for channel, filename in bus_filenames.items()
    }

    decode_choices = not args.no_decode_choices
    decode_containers = not args.no_decode_containers
    allow_truncated = args.no_strict
    allow_excess = args.no_strict
    parser = logreader.Parser(sys.stdin)
    for line, frame in parser.iterlines(keep_unknowns=True):
        # Remote frames carry no signal values to decode.
        if frame is not None and not frame.is_remote_frame:
            dbase = bus_databases.get(frame.channel, default_dbase)

            if dbase is not None:
                line += ' ::'
                line += format_message_by_frame_id(dbase,
                                                   frame.frame_id,
                                                   frame.data,
                                                   decode_choices,
                                                   args.single_line,
                                                   decode_containers,
                                                   force_extended_id=frame.is_extended_frame,
                                                   allow_truncated=allow_truncated,
                                                   allow_excess=allow_excess)

        print(line)


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    decode_parser = subparsers.add_parser(
        'decode',
        description=('Decode "candump" CAN frames read from standard input '
                     'and print them in a human readable format.'),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    decode_parser.add_argument(
        '-c', '--no-decode-choices',
        action='store_true',
        help='Do not convert scaled values to choice strings.')
    decode_parser.add_argument(
        '-t', '--no-decode-containers',
        action='store_true',
        help='Do not decode container messages.')
    decode_parser.add_argument(
        '-s', '--single-line',
        action='store_true',
        help='Print the decoded message on a single line.')
    decode_parser.add_argument(
        '-e', '--encoding',
        help='File encoding.')
    decode_parser.add_argument(
        '--prune',
        action='store_true',
        help='Try to shorten the names of named signal choices.')
    decode_parser.add_argument(
        '--no-strict',
        action='store_true',
        help='Skip database consistency checks.')
    decode_parser.add_argument(
        '-m', '--frame-id-mask',
        type=Integer(0),
        help=('Only compare selected frame id bits to find the message in the '
              'database. By default the candump and database frame ids must '
              'be equal for a match.'))
    decode_parser.add_argument(
        '--bus',
        metavar='CHANNEL:DATABASE',
        action='append',
        type=_parse_bus,
        help=('Decode frames received on CHANNEL (as printed by candump, '
              'e.g. can0) with the given database file. May be given '
              'multiple times. Frames on other channels are decoded with '
              'the default database, or printed undecoded if there is '
              'none.'))
    decode_parser.add_argument(
        'database',
        nargs='?',
        help=('Database file. Optional if at least one --bus option is '
              'specified.'))
    decode_parser.set_defaults(func=_do_decode)
