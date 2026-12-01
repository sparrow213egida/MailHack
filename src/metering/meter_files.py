import csv
from io import BytesIO, StringIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils.exceptions import InvalidFileException


MAX_IMPORT_ROWS = 1000
MAX_UPLOAD_BYTES = 2 * 1024 * 1024


def read_rows(filename, content, fields):
    """Yield row numbers and dictionaries from a CSV or the first XLSX sheet."""
    try:
        if filename.lower().endswith(".csv"):
            text = content.decode("utf-8-sig")
            header_line = text.splitlines()[0] if text else ""
            delimiter = ";" if ";" in header_line else ","
            yield from mapped_rows(csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True), fields)
        elif filename.lower().endswith(".xlsx"):
            # Bound the amount of XML we hand to the spreadsheet reader.
            with ZipFile(BytesIO(content)) as archive:
                entries = archive.infolist()
                if len(entries) > 100 or sum(item.file_size for item in entries) > 16 * 1024 * 1024:
                    raise ValueError("Распакованный XLSX слишком велик.")
            book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
            try:
                sheet = book.worksheets[0]
                sheet.reset_dimensions()
                yield from mapped_rows(sheet.values, fields)
            finally:
                book.close()
        else:
            raise ValueError("Загрузите файл CSV или XLSX.")
    except (BadZipFile, InvalidFileException, DefusedXmlException, ParseError,
            UnicodeError, csv.Error, KeyError, IndexError, OSError) as error:
        raise ValueError("Не удалось прочитать файл. CSV должен быть в UTF-8.") from error


def mapped_rows(rows, fields):
    header = tuple(str(cell or "").strip() for cell in next(rows, ()))
    if len(header) != len(fields) or set(header) != set(fields):
        raise ValueError("Ожидаются столбцы " + ", ".join(fields) + ".")
    for number, values in enumerate(rows, start=2):
        if number > MAX_IMPORT_ROWS + 1:
            raise ValueError(f"В файле допускается до {MAX_IMPORT_ROWS} строк с показаниями.")
        if all(cell in ("", None) for cell in values):
            continue
        if any(cell not in ("", None) for cell in values[len(header):]):
            raise ValueError(f"Строка {number}: лишние столбцы.")
        yield number, {field: values[i] if i < len(values) else None for i, field in enumerate(header)}


def export_file(file_type, fields, rows, *, sheet_name="Показания", strings_as_text=False):
    if file_type == "xlsx":
        book = Workbook(write_only=True)
        sheet = book.create_sheet(sheet_name)
        sheet.append(fields)
        for row in rows:
            if strings_as_text:
                cells = [WriteOnlyCell(sheet, value) for value in row]
                for cell in cells:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
                sheet.append(cells)
            else:
                sheet.append(row)
        output = BytesIO()
        book.save(output)
        return output.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(fields)
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8"
