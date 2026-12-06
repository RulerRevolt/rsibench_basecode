"""SpreadsheetBench-Verified tasks scored after LibreOffice recalculation."""

from __future__ import annotations

import datetime
import inspect
import io
import json
from pathlib import Path
import random
import re
import subprocess
import tempfile
from typing import Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from ..asset_store import AssetStore
from ..sandbox import resolve_soffice_path
from ..task_format import DEFAULT_DOCKERFILE, HarborTaskSpec
from .base import BaseBenchmarkAdapter


_DOCKERFILE = DEFAULT_DOCKERFILE.replace(
    "WORKDIR /workspace",
    "RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-calc "
    "&& rm -rf /var/lib/apt/lists/*\nRUN pip install --no-cache-dir openpyxl==3.1.5\nWORKDIR /workspace",
)

_CELL_RANGE = r"\$?[A-Z]{1,3}\$?[1-9]\d*"
_ANSWER_RANGE = re.compile(
    rf"\s*(?:(?P<sheet>'(?:''|[^'])*'|[^!,]+?)\s*!\s*)?"
    rf"(?P<range>{_CELL_RANGE}(?::{_CELL_RANGE})?|\$?[A-Z]{{1,3}}:\$?[A-Z]{{1,3}}|\$?[1-9]\d*:\$?[1-9]\d*)\s*(?:,|$)",
    re.IGNORECASE,
)


def _answer_ranges(workbook, positions: str, default_sheet: str | None):
    from openpyxl.utils.cell import range_boundaries

    sheets = {name.casefold(): name for name in workbook.sheetnames}
    default = default_sheet or workbook.active.title
    offset = 0
    ranges = []
    while offset < len(positions):
        match = _ANSWER_RANGE.match(positions, offset)
        if match is None:
            raise ValueError(f"Invalid spreadsheet answer range: {positions!r}")
        name = (match["sheet"] or default).strip().strip("'").replace("''", "'")
        sheet = sheets.get(name.casefold())
        if sheet is None:
            raise ValueError(f"Unknown spreadsheet answer sheet: {name!r}")
        bounds = range_boundaries(match["range"].upper())
        if (bounds[2] or 0) > 16384 or (bounds[3] or 0) > 1048576:
            raise ValueError("Answer range exceeds XLSX worksheet dimensions")
        if (bounds[0] or 1) > (bounds[2] or 16384) or (bounds[1] or 1) > (bounds[3] or 1048576):
            raise ValueError("Answer range is reversed")
        ranges.append((sheet, *bounds))
        offset = match.end()
    if not ranges:
        raise ValueError("Missing spreadsheet answer range")
    return ranges


def _cell_matches(actual, expected):
    def normalize(value):
        if isinstance(value, datetime.datetime):
            return value.date().isoformat()
        if isinstance(value, datetime.date):
            return value.isoformat()
        if isinstance(value, str):
            value = value.strip()
            try:
                value = float(value)
            except ValueError:
                return value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return round(value, 2)
        return "" if value is None else value

    actual, expected = normalize(actual), normalize(expected)
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    return actual == expected


def _matches_after_recalculation(output: Path, golden: Path, ranges, binary: str) -> bool:
    from contextlib import closing
    from itertools import zip_longest
    import os
    from zipfile import ZipFile
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        with ZipFile(output) as archive:
            if any(name.casefold().startswith("xl/externallinks/") for name in archive.namelist()):
                return False
        with closing(load_workbook(output, read_only=True, keep_links=False)):
            pass
    except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError, ValueError):
        return False

    with tempfile.TemporaryDirectory(prefix="spreadsheetbench_") as directory:
        scratch = Path(directory)
        result = subprocess.run(
            [binary, f"-env:UserInstallation={(scratch / 'profile').as_uri()}", "--headless",
             "--convert-to", "xlsx", "--outdir", str(scratch), str(output.resolve())],
            # LibreOffice's default thread pool can exhaust the sandbox address space.
            env={**os.environ, "MAX_CONCURRENCY": "1"}, capture_output=True, timeout=40,
        )
        converted = scratch / output.name
        if result.returncode or not converted.is_file():
            error = result.stderr.decode(errors="replace").strip()
            raise ValueError(f"LibreOffice could not recalculate output.xlsx: {error[-500:]}")
        with closing(load_workbook(converted, read_only=True, data_only=True)) as actual, closing(
            load_workbook(golden, read_only=True, data_only=True)
        ) as expected:
            for name, left, top, right, bottom in ranges:
                if name not in actual:
                    return False
                a_sheet, e_sheet = actual[name], expected[name]
                if right is None or bottom is None:
                    a_sheet.reset_dimensions()
                    e_sheet.reset_dimensions()
                bounds = dict(min_col=left, min_row=top, max_col=right, max_row=bottom, values_only=True)
                a_rows = a_sheet.iter_rows(**bounds)
                e_rows = e_sheet.iter_rows(**bounds)
                for a_row, e_row in zip_longest(a_rows, e_rows, fillvalue=()):
                    if any(not _cell_matches(a, e) for a, e in zip_longest(a_row, e_row)):
                        return False
    return True


def _workbook_diff(before, after):
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

    def cell_state(cell):
        if cell is None or cell.value is None:
            return None, "n", "General"
        value = cell.value
        if isinstance(value, (ArrayFormula, DataTableFormula)):
            value = (type(value).__name__, vars(value))
        return value, cell.data_type, cell.number_format

    new_sheets = [sheet for sheet in after.sheetnames if sheet not in before]
    changes = []
    for sheet in after.worksheets:
        # Sparse cell maps avoid expanding large ranges containing formatting and blank rows.
        initial = before[sheet.title]._cells if sheet.title in before else {}
        edited = sheet._cells
        for row, col in sorted(initial.keys() | edited.keys()):
            state = cell_state(edited.get((row, col)))
            if state != cell_state(initial.get((row, col))):
                changes.append((sheet.title, row, col, *state))
    return new_sheets, changes


def _apply_edits(source, output, new_sheets, changes):
    from openpyxl import load_workbook
    from openpyxl.cell.cell import MergedCell
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

    workbook = load_workbook(source, keep_links=False)
    try:
        for title in new_sheets:
            workbook.create_sheet(title)
        for sheet, row, col, value, data_type, number_format in changes:
            cell = workbook[sheet].cell(row, col)
            if isinstance(cell, MergedCell):
                if value is None:
                    continue
                merged = next(item for item in workbook[sheet].merged_cells.ranges if cell.coordinate in item)
                workbook[sheet].unmerge_cells(str(merged))
                cell = workbook[sheet].cell(row, col)
            if data_type == "f" and isinstance(value, tuple):
                constructor = {"ArrayFormula": ArrayFormula, "DataTableFormula": DataTableFormula}[value[0]]
                value = constructor(**value[1])
            cell.value = value
            cell.data_type = data_type
            cell.number_format = number_format
        workbook.save(output)
    finally:
        workbook.close()


def _wrong_workbook(source, output, ranges, wrong):
    from openpyxl import load_workbook
    from openpyxl.cell.cell import MergedCell

    workbook = load_workbook(source, keep_links=False)
    try:
        for name, left, top, right, bottom in ranges:
            sheet = workbook[name] if name in workbook else workbook.create_sheet(name)
            for row in sheet.iter_rows(min_col=left, min_row=top or 1, max_col=right,
                                       max_row=bottom or sheet.max_row):
                for cell in row:
                    if not isinstance(cell, MergedCell):
                        cell.value = wrong
        workbook.save(output)
    finally:
        workbook.close()


def _build_task(seed_id, instruction, ranges, diff, wrong, *, asset_refs=None,
                initial_bytes=None, golden_bytes=None, metadata=None) -> HarborTaskSpec:
    prefix = """#!/usr/bin/env bash
set -euo pipefail
python3 - "${WORKSPACE_DIR:-$PWD}" <<'PY'
import datetime
from pathlib import Path
import sys

ws = Path(sys.argv[1])
"""
    solve_script = (prefix + inspect.getsource(_apply_edits)
                    + f"\n_apply_edits(ws / 'input.xlsx', ws / 'output.xlsx', {diff[0]!r}, {diff[1]!r})\nPY\n")
    decoy_script = (prefix + inspect.getsource(_wrong_workbook)
                    + f"\n_wrong_workbook(ws / 'input.xlsx', ws / 'output.xlsx', {ranges!r}, {wrong!r})\nPY\n")
    verifier = "\n\n".join(inspect.getsource(fn) for fn in (_cell_matches, _matches_after_recalculation))
    test_script = f"""#!/usr/bin/env bash
set -euo pipefail
LOG_DIR="${{VERIFIER_LOG_DIR:-/logs/verifier}}"
mkdir -p "$LOG_DIR"
python3 -I - "${{WORKSPACE_DIR:-$PWD}}" "${{TESTS_DIR:-/tests}}" "$LOG_DIR" <<'PY'
import datetime
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from openpyxl.utils.exceptions import InvalidFileException

RANGES = {ranges!r}
{verifier}
workspace, tests, logs = map(Path, sys.argv[1:])
output = workspace / 'output.xlsx'
passed = False
try:
    if output.is_file() and not output.is_symlink():
        passed = _matches_after_recalculation(output, tests / 'golden.xlsx', RANGES,
                                             os.environ.get('RSI_SOFFICE_BIN') or 'soffice')
except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError, ValueError, subprocess.SubprocessError) as exc:
    print(f'Workbook verification failed: {{exc}}', file=sys.stderr)
    sys.exit(2)
(logs / 'reward.txt').write_text(f'{{float(passed):.1f}}\\n', encoding='utf-8')
PY
"""
    return HarborTaskSpec(
        task_id=f"{seed_id}_g0", seed_id=seed_id, domain="spreadsheetbench", generation=0,
        arm="seed", parent_id=None, operator_used="seed", capability_tag="spreadsheet_manipulation",
        capability_invariants=["Apply the requested calculation or transformation to the input workbook.",
                               "Write the answer in the specified workbook cells."],
        instruction=(f"Open `input.xlsx` and save your completed workbook as `output.xlsx`.\n\n{instruction}"),
        solve_script=solve_script, test_script=test_script, asset_refs=asset_refs or {},
        decoys={"decoy_01_noop_copy.sh": '#!/usr/bin/env bash\nset -euo pipefail\n'
                'ws="${WORKSPACE_DIR:-$PWD}"\ncp -- "$ws/input.xlsx" "$ws/output.xlsx"\n',
                "decoy_02_wrong_values.sh": decoy_script},
        extra_environment_bytes={"workspace/input.xlsx": initial_bytes} if initial_bytes is not None else {},
        extra_test_bytes={"golden.xlsx": golden_bytes} if golden_bytes is not None else {},
        extra_metadata=metadata or {}, dockerfile=_DOCKERFILE, verifier_timeout_sec=60.0, agent_timeout_sec=120.0,
        memory_mb=2048,
    )


class SpreadsheetBenchAdapter(BaseBenchmarkAdapter):
    domain = "spreadsheetbench"

    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        from openpyxl import Workbook

        def workbook_bytes(workbook):
            with io.BytesIO() as stream:
                workbook.save(stream)
                return stream.getvalue()

        def starter(seed_id, instruction, workbook, sheet, cell, formula, expected):
            initial = workbook_bytes(workbook)
            ranges = _answer_ranges(workbook, cell, sheet)
            target = workbook[sheet][cell]
            diff = ([], [(sheet, target.row, target.column, formula, "f", "General")])
            target.value = expected
            return _build_task(seed_id, instruction, ranges, diff, 0,
                               initial_bytes=initial, golden_bytes=workbook_bytes(workbook))

        rollup = Workbook()
        rollup.active.title = "Orders"
        for row in [("Region", "State", "Amount"), ("EU", "Paid", 25), ("EU", "Pending", 100),
                    ("US", "Paid", 90), ("EU", "Paid", 15), ("EU", "Paid", None)]:
            rollup.active.append(row)
        lookup = Workbook()
        lookup.active.title = "Request"
        lookup.active["A2"] = "A-2"
        prices = lookup.create_sheet("Prices")
        for row in [("SKU", "Price"), ("A-1", 11), ("A-2", 24)]:
            prices.append(row)
        return [
            starter("spreadsheetbench_01", "In Orders!E2, use a formula to sum paid EU order amounts.",
                    rollup, "Orders", "E2", '=SUMIFS(C2:C6,A2:A6,"EU",B2:B6,"Paid")', 40),
            starter("spreadsheetbench_02", "In Request!B2, look up the price of the SKU in Request!A2 "
                    "from the Prices sheet. Return Missing for an absent SKU.", lookup, "Request", "B2",
                    '=IFERROR(INDEX(Prices!B2:B3,MATCH(A2,Prices!A2:A3,0)),"Missing")', 24),
        ]

    def default_operators(self) -> list[dict[str, Any]]:
        return [
            {"name": "conditional_multi_criteria_rollup", "weight": 1.0,
             "description": "Add conditions to a formula-based rollup.",
             "instructions": "Use SUMIFS, COUNTIFS, or INDEX/MATCH to handle several criteria, blanks, and ties.",
             "verifier_pattern": "Check results on rows that meet some but not all criteria."},
            {"name": "cross_sheet_reconciliation", "weight": 1.0,
             "description": "Reconcile keys and exceptions across worksheets.",
             "instructions": "Match records between sheets and account for missing or duplicate keys.",
             "verifier_pattern": "Verify matched results and explicit exceptions at the answer cells."},
            {"name": "perturbed_workbook_invariance", "weight": 1.0,
             "description": "Recheck the same transformation on changed inputs.",
             "instructions": "Require reusable formulas or a script for a second workbook with perturbed rows.",
             "verifier_pattern": "Recalculate both outputs and compare the second to the hidden case_2_golden.xlsx."},
            {"name": "temporal_bucket_formula_chain", "weight": 1.0,
             "description": "Combine date filtering with period aggregation.",
             "instructions": "Compute period totals or a running total from date-bounded source rows.",
             "verifier_pattern": "Check typed date cells, empty periods, and rows exactly on date boundaries."},
        ]

    def default_difficulty_guidance(self) -> str:
        return ("Increase formula and transformation depth through cross-sheet lookups, dynamic recalculation, "
                "and boundary cases. Keep the workbook grid small and use each additional field in the calculation.")

    def load_external_seeds(
        self, source_path: Path, limit: int | None = None, *, asset_store: AssetStore | None = None, seed: int = 42,
    ) -> list[HarborTaskSpec]:
        from contextlib import closing
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException

        if limit is not None and limit <= 0:
            return []
        binary = resolve_soffice_path()
        if binary is None:
            raise FileNotFoundError("SpreadsheetBench requires LibreOffice (RSI_SOFFICE_BIN or soffice on PATH)")
        root = Path(source_path)
        items = json.loads((root / "dataset.json").read_text(encoding="utf-8"))
        random.Random(seed).shuffle(items)
        store = asset_store if asset_store is not None else AssetStore()
        seeds = []
        with tempfile.TemporaryDirectory(prefix="spreadsheetbench_preflight_") as directory:
            output = Path(directory) / "output.xlsx"
            for item in items:
                identifier = str(item["id"])
                if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
                    continue
                base = root / "spreadsheet" / identifier / f"1_{identifier}"
                initial, golden = (base.with_name(base.name + suffix)
                                   for suffix in ("_init.xlsx", "_golden.xlsx"))
                if not initial.is_file() or not golden.is_file():
                    continue
                try:
                    with closing(load_workbook(initial, keep_links=False)) as before, closing(
                        load_workbook(golden, keep_links=False)
                    ) as after:
                        ranges = _answer_ranges(after, item["answer_position"], item.get("answer_sheet"))
                        diff = _workbook_diff(before, after)
                    if not diff[0] and not diff[1]:
                        continue
                    _apply_edits(initial, output, *diff)
                    if not _matches_after_recalculation(output, golden, ranges, str(binary)):
                        continue
                    # LibreOffice emits the source basename, so stage the NOP with the same name as an agent output.
                    output.write_bytes(initial.read_bytes())
                    if _matches_after_recalculation(output, golden, ranges, str(binary)):
                        continue
                    wrong = 0
                    _wrong_workbook(initial, output, ranges, wrong)
                    if _matches_after_recalculation(output, golden, ranges, str(binary)):
                        wrong = "WRONG"
                        _wrong_workbook(initial, output, ranges, wrong)
                        if _matches_after_recalculation(output, golden, ranges, str(binary)):
                            continue
                except (BadZipFile, InvalidFileException, OSError, ParseError, ValueError, subprocess.SubprocessError):
                    continue

                answer_sheet = item.get("answer_sheet") or ranges[0][0]
                instruction = (
                    f"{item['instruction']}\n\nTarget Sheet: `{answer_sheet}`\n"
                    f"Answer Position: `{item['answer_position']}`\n"
                    f"Instruction Type: {item['instruction_type']}"
                )
                seeds.append(_build_task(
                    f"spreadsheetbench_verified_{identifier}", instruction, ranges, diff, wrong,
                    asset_refs={"workspace/input.xlsx": {"sha256": store.put_file(initial), "mode": "copy"},
                                "tests/golden.xlsx": {"sha256": store.put_file(golden), "mode": "ro"}},
                    metadata={"benchmark": "spreadsheetbench_verified", "source_task_id": identifier,
                              "instruction_type": item["instruction_type"], "answer_position": item["answer_position"],
                              "answer_sheet": answer_sheet},
                ))
                if len(seeds) == limit:
                    break
        return seeds
