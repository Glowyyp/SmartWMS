"""
services/export_service.py — Generador de reportes Excel (.xlsx) y CSV (UTF-8 BOM) para Power BI.

Exclusivo para el módulo de exportación BI del rol Supervisor.
Produce tablas normalizadas, encabezados claros, tipos numéricos/fechas consistentes y
codificación UTF-8 con BOM en CSV para importación directa en Microsoft Power BI y Excel.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime
from typing import Any, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


DATASET_DEFINITIONS: dict[str, tuple[str, str]] = {
    "usuarios": ("Usuarios", "usuarios.csv"),
    "pedidos": ("Pedidos", "pedidos.csv"),
    "metricas": ("Métricas de rendimiento", "metricas_rendimiento.csv"),
    "productos": ("Métricas de productos", "metricas_productos.csv"),
    "actividad": ("Actividad (LOG)", "actividad_log.csv"),
    "inventario": ("Movimientos de inventario", "movimientos_inventario.csv"),
    "demanda": ("Demanda de productos", "demanda_productos.csv"),
    "demanda_detalle": ("Detalle demanda por pedido", "detalle_demanda_por_pedido.csv"),
    "sesiones": ("Sesiones históricas", "sesiones_historicas.csv"),
}


def format_iso_dt(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.strftime("%Y-%m-%d %H:%M:%S")


def build_excel_workbook(
    datasets: dict[str, tuple[Sequence[str], Sequence[Sequence[Any]]]],
) -> bytes:
    """
    Construye un archivo Excel (.xlsx) estructurado con una hoja por dataset.
    `datasets` mapea clave -> (headers, rows).
    """
    wb = Workbook()
    # Remover hoja por defecto solo después de crear las hojas reales
    default_ws = wb.active

    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="0F172A")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    thin_side = Side(style="thin", color="E2E8F0")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ordered_keys = [k for k in DATASET_DEFINITIONS.keys() if k in datasets]
    for key in datasets.keys():
        if key not in ordered_keys:
            ordered_keys.append(key)

    for key in ordered_keys:
        headers, rows = datasets[key]
        sheet_title = DATASET_DEFINITIONS.get(key, (key.capitalize(), f"{key}.csv"))[0]
        # Excel limita nombres de hojas a 31 caracteres
        safe_title = sheet_title[:31]
        ws = wb.create_sheet(title=safe_title)

        ws.append(list(headers))
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            cell.border = cell_border
        ws.row_dimensions[1].height = 24

        col_widths = [max(len(str(h)) + 4, 12) for h in headers]

        for row_idx, row_values in enumerate(rows, start=2):
            clean_row = ["" if v is None else v for v in row_values]
            ws.append(clean_row)
            is_zebra = row_idx % 2 == 1
            for col_idx, val in enumerate(clean_row, start=1):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.font = body_font
                cell.border = cell_border
                if is_zebra:
                    cell.fill = zebra_fill
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")
                text_len = len(str(val))
                if text_len + 3 > col_widths[col_idx - 1]:
                    col_widths[col_idx - 1] = min(text_len + 3, 52)

        for col_idx, width in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = width

        ws.freeze_panes = "A2"
        if headers:
            last_col = get_column_letter(len(headers))
            last_row = max(1, len(rows) + 1)
            ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    if len(wb.sheetnames) > 1 and default_ws in wb.worksheets:
        wb.remove(default_ws)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output.getvalue()


def build_csv_bytes(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> bytes:
    """Genera un archivo CSV con BOM UTF-8 (compatible con Power BI y Excel en español)."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=",", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(list(headers))
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def build_csv_zip_bundle(
    datasets: dict[str, tuple[Sequence[str], Sequence[Sequence[Any]]]],
) -> bytes:
    """Empaqueta todos los datasets CSV (UTF-8 BOM) en un archivo ZIP listo para Power BI."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for key, (headers, rows) in datasets.items():
            filename = DATASET_DEFINITIONS.get(key, (key, f"{key}.csv"))[1]
            zf.writestr(filename, build_csv_bytes(headers, rows))
    output.seek(0)
    return output.getvalue()
