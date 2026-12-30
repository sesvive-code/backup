"""Read original cells for an indexed spreadsheet region."""

import csv
import math
from datetime import date, time, timedelta
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile

import xlrd
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from db import DATA_DIR, FOLDERS


def source_path(indexed_path, mtime, size):
    relative = PurePosixPath(indexed_path)
    if (len(relative.parts) < 2 or relative.parts[0] not in FOLDERS
            or ".." in relative.parts or any(":" in part or chr(92) in part for part in relative.parts)):
        raise ValueError("Invalid indexed spreadsheet path.")
    root = DATA_DIR.resolve()
    path = root.joinpath(*relative.parts).resolve()
    if not path.is_relative_to(root / relative.parts[0]):
        raise ValueError("Indexed spreadsheet is outside its document folder.")
    try:
        stat = path.stat()
    except OSError as exc:
        raise ValueError("The indexed spreadsheet is unavailable on disk.") from exc
    if (stat.st_mtime, stat.st_size) != (mtime, size):
        raise ValueError("The spreadsheet changed since indexing. Reindex it before reading rows.")
    return path


def json_cell(value):
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def excel_rows(path, sheet, start, end):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in book.sheetnames:
            raise ValueError("Sheet was not found in the indexed workbook.")
        worksheet = book[sheet]
        if worksheet.max_row is not None and end + 1 > worksheet.max_row:
            raise ValueError("Requested rows extend past the end of the sheet.")
        return list(worksheet.iter_rows(min_row=start + 1, max_row=end + 1, values_only=True))
    finally:
        book.close()


def legacy_rows(path, sheet, start, end):
    with xlrd.open_workbook(path, on_demand=True) as book:
        if sheet not in book.sheet_names():
            raise ValueError("Sheet was not found in the indexed workbook.")
        worksheet = book.sheet_by_name(sheet)
        if end >= worksheet.nrows:
            raise ValueError("Requested rows extend past the end of the sheet.")
        return [
            [
                None if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK)
                else xlrd.xldate_as_datetime(cell.value, book.datemode) if cell.ctype == xlrd.XL_CELL_DATE
                else bool(cell.value) if cell.ctype == xlrd.XL_CELL_BOOLEAN
                else xlrd.error_text_from_code.get(cell.value, "#ERROR!") if cell.ctype == xlrd.XL_CELL_ERROR
                else cell.value
                for cell in worksheet.row(row)
            ]
            for row in range(start, end + 1)
        ]


def csv_rows(path, sheet, start, end):
    if sheet not in ("", "csv"):
        raise ValueError("For CSV files, use csv as the sheet name.")
    rows = []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as stream:
        records = (row for row in csv.reader(stream) if row)
        for number, row in enumerate(records):
            if start <= number <= end:
                rows.append(row)
            if number == end:
                break
    return rows


def read_rows(path: Path, sheet, start, end):
    reader = {
        ".xlsx": excel_rows, ".xlsm": excel_rows, ".xls": legacy_rows, ".csv": csv_rows,
    }.get(path.suffix.lower())
    if reader is None:
        raise ValueError("The indexed file must be XLSX, XLSM, XLS or CSV.")
    try:
        rows = reader(path, sheet, start, end)
    except (OSError, BadZipFile, InvalidFileException, xlrd.XLRDError, csv.Error) as exc:
        raise ValueError("The indexed spreadsheet could not be read.") from exc
    if len(rows) != end - start + 1:
        raise ValueError("Requested rows extend past the end of the sheet.")
    return [
        {"row": number, "cells": [json_cell(cell) for cell in cells]}
        for number, cells in enumerate(rows, start)
    ]
