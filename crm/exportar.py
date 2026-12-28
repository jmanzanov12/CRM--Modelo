"""Generación de archivos Excel para descargar."""
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from flask import send_file
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .utils import ahora


def excel(nombre_archivo, titulo_hoja, encabezados, filas):
    """Arma un .xlsx de una hoja con encabezados en negrita, filtros y columnas ajustadas, y lo envía."""
    return libro(nombre_archivo, [(titulo_hoja, encabezados, filas)])


def libro(nombre_archivo, hojas):
    """Arma un .xlsx con varias hojas. `hojas` = [(título, encabezados, filas), ...]."""
    wb = Workbook()
    wb.remove(wb.active)
    usados = set()
    for titulo, encabezados, filas in hojas:
        nombre = titulo[:31]
        while nombre in usados:
            nombre = nombre[:28] + f"_{len(usados)}"
        usados.add(nombre)
        _hoja(wb.create_sheet(nombre), encabezados, filas)
    salida = BytesIO()
    wb.save(salida)
    salida.seek(0)
    _auditar_exportacion(nombre_archivo, sum(len(h[2]) for h in hojas))
    return send_file(
        salida, as_attachment=True,
        download_name=f"{nombre_archivo}_{ahora():%Y%m%d_%H%M}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _hoja(ws, encabezados, filas):
    ws.append(encabezados)
    for celda in ws[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1F4E79")
        celda.alignment = Alignment(vertical="center", wrap_text=True)
    anchos = [len(str(e)) for e in encabezados]
    for fila in filas:
        valores = []
        for i, v in enumerate(fila):
            if isinstance(v, Decimal):
                v = float(v)
            valores.append(v)
            if i < len(anchos):
                anchos[i] = max(anchos[i], min(len(str(v)) if v is not None else 0, 60))
        ws.append(valores)
    for i, ancho in enumerate(anchos, start=1):
        ws.column_dimensions[get_column_letter(i)].width = ancho + 2
        for celda in ws.iter_rows(min_row=2, min_col=i, max_col=i):
            c = celda[0]
            if isinstance(c.value, datetime):
                c.number_format = "DD/MM/YYYY HH:MM"
            elif isinstance(c.value, date):
                c.number_format = "DD/MM/YYYY"
            elif isinstance(c.value, float):
                c.number_format = "#,##0.00"
    ws.freeze_panes = "A2"
    if filas:
        ws.auto_filter.ref = ws.dimensions


PLANTILLA_COLUMNAS = [
    ("Cédula", "0401234567"), ("Nombre", "PEREZ LOPEZ JUAN CARLOS"), ("Número de operación", "OP-000123"),
    ("Producto", "Consumo"), ("Agencia", "Matriz"), ("Monto original", 5000), ("Saldo capital", 3200.50),
    ("Saldo vencido", 850), ("Saldo total", 3500.75), ("Días mora", 95), ("Cuotas vencidas", 3),
    ("Fecha concesión", date(2024, 3, 15)), ("Fecha vencimiento", date(2027, 3, 15)),
    ("Teléfono", "062980000"), ("Celular", "0991234567"), ("Email", "socio@correo.com"),
    ("Dirección", "Calle Sucre y Bolívar"), ("Dirección trabajo", ""), ("Garante", "GOMEZ ANA"),
    ("Cédula garante", "0407654321"), ("Número juicio", ""), ("Juzgado", ""), ("Estado procesal", ""),
    ("Ciudad", "Ibarra"), ("Fecha próximo pago", date(2026, 12, 20)), ("Valor cuota", 180.5),
    ("Origen operación", "NUEVA"), ("Novación", ""), ("Meses de gracia", 0), ("Fecha próximo pago capital", None),
    ("Asignar a", ""),
]


def plantilla_cartera():
    wb = Workbook()
    ws = wb.active
    ws.title = "Cartera"
    ws.append([c for c, _ in PLANTILLA_COLUMNAS])
    ws.append([v for _, v in PLANTILLA_COLUMNAS])
    for i, celda in enumerate(ws[1], start=1):
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1F4E79" if i <= 3 else "5B9BD5")
        ws.column_dimensions[get_column_letter(i)].width = max(len(celda.value) + 4, 14)
    ws["A2"].number_format = "@"
    ws["L2"].number_format = ws["M2"].number_format = "DD/MM/YYYY"
    ws.cell(row=2, column=[c for c, _ in PLANTILLA_COLUMNAS].index("Fecha próximo pago") + 1).number_format = "DD/MM/YYYY"
    ayuda = wb.create_sheet("Instrucciones")
    for linea in [
        "Instrucciones de la plantilla de cartera",
        "",
        "1. Las columnas en azul oscuro (Cédula, Nombre, Número de operación) son obligatorias.",
        "2. Las demás son opcionales: si no las tiene, puede borrarlas.",
        "3. Una fila por operación (crédito). Un socio puede tener varias filas.",
        "4. Cada carga debe traer TODA la cartera vigente de ese tipo (judicial o extrajudicial).",
        "   Las operaciones que no vengan se marcan como RETIRADAS (su historial se conserva).",
        "5. 'Asignar a' es opcional: escriba el usuario del CRM para forzar la asignación.",
        "   Si se deja vacío, el sistema asigna automáticamente y de forma equilibrada.",
        "6. Fechas en formato dd/mm/aaaa. Montos sin símbolo de moneda.",
        "7. 'Fecha próximo pago' y 'Valor cuota' sirven para los recordatorios de pago (cartera preventiva)",
        "   y los avisos de mora temprana que el CRM envía al socio por correo, SMS o WhatsApp.",
        "8. 'Meses de gracia' (0 si no tiene), 'Origen operación' (NUEVA, RENOVADA, NOVACIÓN, REFINANCIAMIENTO o",
        "   REESTRUCTURACIÓN) y 'Novación' (SÍ o NO) identifican los créditos en gracia y activan su cobranza",
        "   preventiva. 'Fecha próximo pago capital' ayuda a saber cuándo es la primera cuota.",
        "9. Se aceptan otros nombres de columna habituales de los cores (p. ej. 'Identificación',",
        "   'Crédito', 'Saldo', 'Oficina'). Así puede subir el reporte del core casi sin cambios.",
    ]:
        ayuda.append([linea])
    ayuda["A1"].font = Font(bold=True, size=13)
    ayuda.column_dimensions["A"].width = 100
    salida = BytesIO()
    wb.save(salida)
    salida.seek(0)
    return send_file(salida, as_attachment=True, download_name="plantilla_cartera.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _auditar_exportacion(nombre, filas):
    """Bitácora de accesos (LOPDP): quién descargó qué información."""
    from flask import has_request_context

    from .models import db
    from .utils import auditar

    if has_request_context():
        auditar("Exportación a Excel", f"{nombre}: {filas} fila(s)")
        db.session.commit()
