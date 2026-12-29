from collections import defaultdict

from ...errors import ParseError
from ..signal import Signal


def num(number_as_string: str) -> int | float:
    """Convert given string to an integer or a float.

    """

    try:
        return int(number_as_string)
    except ValueError:
        pass

    try:
        return float(number_as_string)
    except ValueError:
        raise ParseError('Expected integer or floating point number.') from None


def parse_int(number_as_string: str, what: str, base: int = 10) -> int:
    """Convert given string to an integer or raise a ParseError naming `what`."""

    try:
        return int(number_as_string, base)
    except ValueError:
        raise ParseError(f"Expected an integer for {what}, but got "
                         f"'{number_as_string}'.") from None


def parse_float(number_as_string: str, what: str) -> float:
    """Convert given string to a float or raise a ParseError naming `what`."""

    try:
        return float(number_as_string)
    except ValueError:
        raise ParseError(f"Expected a number for {what}, but got "
                         f"'{number_as_string}'.") from None


def _signal_definition(signal: Signal) -> tuple[object, ...]:
    """Return everything that defines a KCD or SYM signal except its name
    and multiplexer id.

    """

    return (signal.start,
            signal.length,
            signal.byte_order,
            signal.is_signed,
            type(signal.conversion),
            signal.scale,
            signal.offset,
            signal.is_float,
            None if signal.choices is None else list(signal.choices.items()),
            signal.minimum,
            signal.maximum,
            signal.unit,
            signal.comments,
            signal.receivers,
            signal.spn,
            signal.raw_initial)


def merge_repeated_signals(signals: list[Signal]) -> list[Signal]:
    """A signal sent under several multiplexer ids is listed once
    per id in KCD and SYM files. Return the signals with each such signal
    loaded once with all of its ids. A name whose listings differ in
    any other way, or repeat an id, is left as it is.

    """

    signals_by_name = defaultdict(list)

    for signal in signals:
        signals_by_name[signal.name].append(signal)

    merged_names = set()

    for name, listings in signals_by_name.items():
        multiplexer_ids = [multiplexer_id
                           for listing in listings
                           for multiplexer_id in listing.multiplexer_ids or []]
        definition = _signal_definition(listings[0])

        if (len(listings) > 1
                and len(set(multiplexer_ids)) == len(multiplexer_ids)
                and all(_signal_definition(listing) == definition
                        for listing in listings[1:])):
            listings[0].multiplexer_ids = multiplexer_ids
            merged_names.add(name)

    return [signal
            for signal in signals
            if (signal.name not in merged_names
                or signal is signals_by_name[signal.name][0])]
