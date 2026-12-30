# AGENTS.md

## Project Overview

`cantools` is a Python (>= 3.11) library and CLI for working with CAN bus databases and frames. Core capabilities include:

- Loading, inspecting, merging, and dumping CAN database formats: **DBC**, **ARXML** (System and ECU Extract), **SYM**, and **KCD**.
- Encoding and decoding CAN messages (including multiplexed messages, container messages, J1939, and AUTOSAR End-to-End / SecOC).
- Generating C source code (`pack`/`unpack`/`encode`/`decode`/`is_in_range`/`is_in_phys_range`) from CAN databases.
- CLI utilities (`cantools` entrypoint): `decode`, `monitor`, `dump`, `convert`, `list`, `plot`, and `generate_c_source`.
- Programmatic CAN bus testing (`cantools.tester`) and CAN log file parsing (`cantools.logreader`).

## Repository & Code Structure

- `src/cantools/`
  - `__init__.py`, `__main__.py`: CLI entrypoint (`cantools`) and top-level exports.
  - `database/`
    - `__init__.py`: `load_file`, `load_string`, `dump_file`, `dump_string`, and format dispatch.
    - `conversion.py`, `namedsignalvalue.py`, `utils.py`, `errors.py`: Signal value scaling/conversion, named choices, bit-offset helpers, and database exceptions.
    - `can/`
      - `database.py`, `internal_database.py`: `Database` and `InternalDatabase` models.
      - `message.py`, `signal.py`, `signal_group.py`, `node.py`, `bus.py`: Core CAN domain objects, codec/signal-tree construction, encoding/decoding, and strict layout checks.
      - `c_source.py`: C source/header/fuzzer code generator.
      - `formats/`
        - `dbc/`: DBC loader (`dbc_loader.py`), writer (`dbc_writer.py`), and DBC-specific metadata (`dbc_specifics.py`, attributes, environment variables).
        - `arxml/`: AUTOSAR XML loaders (`system_loader.py`, `ecu_extract_loader.py`) and ARXML specifics (E2E, SecOC, bus/message/node/database specifics).
        - `sym.py`: PCAN SYM loader and dumper.
        - `kcd.py`: Kayak KCD loader and dumper.
    - `diagnostics/`: **Deprecated** diagnostics/DID/CDD support (`database.py`, `did.py`, `data.py`, `formats/cdd.py`).
  - `subparsers/`: CLI subcommands (`convert.py`, `decode.py`, `dump/`, `generate_c_source.py`, `list.py`, `monitor.py`, `plot.py`).
  - `autosar/`: AUTOSAR End-to-End protection (`end_to_end.py`) and SecOC (`secoc.py`, `snakeauth.py`).
  - `tester.py`: Automated CAN ECU testing helper.
  - `logreader.py`: CAN log file reader (candump, etc.).
  - `j1939.py`: J1939 frame ID helpers.
  - `typechecking.py`, `errors.py`: Shared type aliases and base errors.
- `tests/`
  - Unit and integration tests (`test_*.py`).
  - `tests/files/`: Sample databases and golden expected outputs (including `tests/files/c_source/` for generated C files).
  - `tests/test_c_code/`: CMake-based C test suite that compiles and runs generated C code.
- `docs/`, `examples/`: Sphinx documentation and usage examples.

## Deprecated Functionality

**Do not spend effort fixing, refactoring, or extending deprecated functionality unless explicitly requested.**

- In particular, **diagnostics / CDD parsing** (`src/cantools/database/diagnostics/`, including `formats/cdd.py`) is deprecated. Leave it untouched unless the task specifically asks for a change there.
- Keep existing deprecation paths intact without breaking backwards compatibility unnecessarily, and focus work on actively maintained CAN database formats, codecs, C code generation, and CLI tools.

## Development & Verification

Use existing tooling configured in `pyproject.toml` and `tox.ini`:

- **Tests:** `pytest` (or targeted `pytest tests/test_<area>.py`)
- **Linting:** `ruff check src tests`
- **Type checking:** `mypy .` (CI checks `--python-version 3.11` through `3.15`). Note that `cantools.database.can.formats.arxml` and `cantools.database.can.formats.dbc` enforce strict mypy rules.
- **Generated C code tests (when touching `c_source.py`):**
  ```bash
  cmake -S tests/test_c_code -B tests/test_c_code/build
  cmake --build tests/test_c_code/build --target run_tests
  ```
  (equivalent to `tox -e codegen`).
