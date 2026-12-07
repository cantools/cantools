"""User callbacks bypass the disk cache without losing source or sorting context."""
import tempfile
from pathlib import Path

import pytest

import cantools.database


@pytest.fixture
def workspace():
    # Tox may omit username variables on Windows; avoid pytest's user-named tmp root.
    with tempfile.TemporaryDirectory(prefix="cantools-cache-") as directory:
        yield Path(directory)


def ascending(signals):
    return sorted(signals, key=lambda signal: signal.name)


def descending(signals):
    return sorted(signals, key=lambda signal: signal.name, reverse=True)


def write_dbc(path: Path, alpha_start: int):
    path.write_text(
        'VERSION ""\nNS_ :\nBS_:\nBU_: ECU\n'
        'BO_ 100 Example: 8 ECU\n'
        f' SG_ Alpha : {alpha_start}|8@1+ (1,0) [0|255] "" ECU\n'
        f' SG_ Zulu : {8 - alpha_start}|8@1+ (1,0) [0|255] "" ECU\n'
    )


@pytest.mark.parametrize('order', [(0, 1, 0), (1, 0, 1), (0, 0, 0), (1, 1, 1)])
@pytest.mark.parametrize('dimension', ['callback', 'input_file'])
def test_cached_custom_sort_preserves_context(workspace, order, dimension):
    first, second = workspace / 'first.dbc', workspace / 'second.dbc'
    write_dbc(first, 0)
    write_dbc(second, 8)
    contexts = [(first, ascending),
                (first, descending) if dimension == 'callback' else (second, ascending)]
    references = []
    for filename, callback in contexts:
        db = cantools.database.load_file(filename, sort_signals=callback)
        message = db.get_message_by_frame_id(100)
        references.append(([signal.name for signal in message.signals],
                           message.decode(bytes.fromhex('3011000000000000'))))
    assert references[0] != references[1]
    for index in order:
        filename, callback = contexts[index]
        db = cantools.database.load_file(filename, sort_signals=callback,
                                         cache_dir=workspace / 'cache')
        message = db.get_message_by_frame_id(100)
        assert ([signal.name for signal in message.signals],
                message.decode(bytes.fromhex('3011000000000000'))) == references[index]


def test_cached_local_sort_callback_does_not_require_pickle(workspace):
    filename = workspace / 'example.dbc'
    write_dbc(filename, 0)

    def local_sort(signals):
        return sorted(signals, key=lambda signal: signal.name)

    for _ in range(2):
        db = cantools.database.load_file(filename, sort_signals=local_sort,
                                         cache_dir=workspace / 'cache')
        assert db.decode_message(100, bytes.fromhex('3011000000000000')) == {'Alpha': 48, 'Zulu': 17}
