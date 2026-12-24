"""Modelos de documentos y correos con campos automáticos.

Un modelo (Plantilla) es un texto o un archivo Word con campos entre llaves dobles, por ejemplo:

    Yo, {{nombre}}, con cédula {{cedula}}, me comprometo a pagar {{acuerdo_total}}
    ({{acuerdo_total_letras}}) según el siguiente detalle:
    {{tabla_pagos}}

Al generarlo, el sistema reemplaza cada campo con los datos del socio, de la operación y del
acuerdo de pago. El resultado se guarda como documento Word en la ficha del socio, o se envía
por correo al socio si el modelo es de tipo "correo".
"""
import io
import os
import re
import uuid
from html import escape

from flask import current_app

from .models import Documento, Plantilla, db
from .utils import ahora, dinero, fecha_txt, hoy

CAMPO = re.compile(r"\{\{\s*([a-zA-Z_áéíóúñ]+)\s*\}\}")

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]

# Campos disponibles: (clave, descripción). Se muestran como ayuda al crear los modelos.
CAMPOS = [
    ("Socio", [
        ("nombre", "Nombre completo del socio"), ("cedula", "Cédula"), ("celular", "Celular"),
        ("telefono", "Teléfono"), ("email", "Correo del socio"), ("direccion", "Dirección de domicilio"),
        ("direccion_trabajo", "Dirección de trabajo"), ("agencia", "Agencia"),
    ]),
    ("Operación", [
        ("operacion", "Número de operación"), ("producto", "Producto"), ("tipo_cartera", "Judicial o extrajudicial"),
        ("monto_original", "Monto concedido"), ("saldo_capital", "Saldo de capital"),
        ("saldo_vencido", "Valor vencido"), ("saldo_total", "Saldo total"),
        ("saldo_total_letras", "Saldo total en letras"), ("dias_mora", "Días de mora"),
        ("fecha_proximo_pago", "Fecha del próximo pago"), ("valor_cuota", "Valor de la cuota"),
        ("valor_vencido", "Valor vencido (o de la cuota)"),
        ("fecha_concesion", "Fecha de concesión"), ("garante", "Nombre del garante"),
        ("cedula_garante", "Cédula del garante"),
    ]),
    ("Juicio", [
        ("numero_juicio", "Número de juicio"), ("juzgado", "Juzgado / unidad judicial"),
        ("estado_procesal", "Etapa procesal actual"),
    ]),
    ("Acuerdo de pago", [
        ("acuerdo_tipo", "Acuerdo de pago o Acta transaccional"), ("acuerdo_fecha", "Fecha del acuerdo"),
        ("acuerdo_total", "Valor total acordado"), ("acuerdo_total_letras", "Valor total en letras"),
        ("entrada", "Valor de la entrada"), ("entrada_letras", "Entrada en letras"),
        ("numero_pagos", "Número de pagos del plan"), ("primera_fecha", "Fecha del primer pago"),
        ("ultima_fecha", "Fecha del último pago"), ("tabla_pagos", "Tabla con fechas y valores de cada pago"),
        ("proxima_cuota_fecha", "Fecha del próximo pago"), ("proxima_cuota_valor", "Valor del próximo pago"),
        ("valor_vencido_acuerdo", "Valor atrasado del acuerdo"), ("saldo_acuerdo", "Saldo pendiente del acuerdo"),
        ("deuda_original", "Deuda reconocida al firmar"), ("deuda_original_letras", "Deuda reconocida en letras"),
        ("valor_condonado", "Valor condonado"), ("valor_condonado_letras", "Valor condonado en letras"),
        ("motivo_condonacion", "Motivo de la condonación"),
    ]),
    ("Generales", [
        ("fecha_hoy", "Fecha de hoy (08/12/2026)"), ("fecha_hoy_letras", "Fecha de hoy (8 de diciembre de 2026)"),
        ("ciudad", "Ciudad"), ("institucion", "Nombre de la cooperativa"), ("responsable", "Usuario responsable"),
        ("responsable_email", "Correo del responsable"), ("responsable_telefono", "Teléfono del responsable"),
    ]),
]
# Datos de la institución que el administrador completa una vez (Administración → Datos de la institución)
CAMPOS_INSTITUCION = [
    ("institucion", "Nombre completo de la cooperativa", "Cooperativa de Ahorro y Crédito … Ltda."),
    ("institucion_ruc", "RUC de la cooperativa", ""),
    ("institucion_domicilio", "Domicilio principal", "Cantón …, Parroquia …, Calle …"),
    ("institucion_telefono", "Teléfono de atención a socios (sale en los avisos de pago)", "06 2 000 000"),
    ("institucion_correos_notificacion", "Correos de la cooperativa para notificaciones", "legal@…; cobranzas@…"),
    ("ciudad", "Ciudad donde se firman los documentos", "Quito"),
    ("gerente_titulo", "Título del gerente (Ing., Econ., Dr.)", "Ing."),
    ("gerente_nombre", "Nombre del gerente general", ""),
    ("gerente_cedula", "Cédula del gerente", ""),
    ("gerente_datos", "Otros datos del gerente (nacionalidad, estado civil, edad, profesión)", "ecuatoriano, de estado civil …, de … años de edad, de profesión …"),
    ("procurador_titulo", "Título del procurador judicial", "Ab."),
    ("procurador_nombre", "Nombre del procurador judicial", ""),
    ("procurador_cedula", "Cédula del procurador", ""),
    ("procurador_matricula", "Matrícula profesional del procurador", ""),
    ("procurador_datos", "Otros datos del procurador (edad, estado civil, domicilio)", "de … años de edad, de estado civil …, domiciliado en …"),
    ("procurador_email", "Correo del procurador", ""),
    # Demandas: segundo procurador (opcional) y datos que se repiten en todas las demandas
    ("procurador2_titulo", "Título del segundo procurador (opcional)", "Ab."),
    ("procurador2_nombre", "Nombre del segundo procurador judicial (opcional)", ""),
    ("procurador2_cedula", "Cédula del segundo procurador", ""),
    ("procurador2_matricula", "Matrícula profesional del segundo procurador", ""),
    ("procurador2_datos", "Otros datos del segundo procurador (edad, estado civil, domicilio)", "de … años de edad, de estado civil …, domiciliada en …"),
    ("procurador2_email", "Correo del segundo procurador", ""),
    ("demanda_unidad_judicial", "Unidad judicial por defecto para las demandas", "Unidad Judicial Civil con sede en …"),
    ("demanda_correos_notificacion", "Correos para notificaciones en las demandas", "legal@…; abogado@…"),
    ("demanda_literal_citacion", "Literal del pagaré donde el deudor fija su correo para citaciones", "H"),
    ("demanda_literal_vencimiento", "Literal del pagaré que permite declarar el plazo vencido", "E"),
    ("sbu_vigente", "Salario básico unificado vigente (para el tope del procedimiento monitorio)", "482"),
]
CAMPOS.append(("Institución (se configura una vez)", [(c, d) for c, d, _ in CAMPOS_INSTITUCION]))
CAMPOS[-2][1].extend([("acuerdo_fecha_formal", "Fecha del acuerdo formal (a los 20 días del mes de octubre del año dos mil veintiséis)"),
                      ("fecha_hoy_formal", "Fecha de hoy formal")])
CLAVES = {c for _, lista in CAMPOS for c, _ in lista}

# Campos que no salen de la base: se piden al generar el documento. Etiqueta y si es texto largo.
CAMPOS_A_PEDIR = {
    "tratamiento_socio": ("Trato al socio", "Ej.: la señora / el señor", False),
    "estado_civil_socio": ("Estado civil del socio", "Ej.: casada", False),
    "edad_socio": ("Edad del socio", "Ej.: 39", False),
    "ocupacion_socio": ("Ocupación del socio", "Ej.: Docente", False),
    "antecedentes": ("Antecedentes", "Escriba los numerales 1.1, 1.2…", True),
    "controversia": ("Controversia", "Qué reclama el socio y qué sostiene la cooperativa", True),
    "liquidacion": ("Liquidación / reconocimiento de la deuda", "Puede pegar la tabla desde Excel (se convierte en tabla)", True),
    "condiciones_especiales": ("Condiciones especiales (opcional)", "Ej.: restitución de condiciones originales", True),
    "forma_de_pago_detalle": ("Detalle de la forma de pago (opcional)", "Puede pegar la tabla de pagos detallada desde Excel", True),
}


# --------------------------------------------------------------------------
# Números y fechas en letras
# --------------------------------------------------------------------------
_UNIDADES = ["", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce",
             "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte",
             "veintiuno", "veintidós", "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete",
             "veintiocho", "veintinueve"]
_DECENAS = ["", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa"]
_CENTENAS = ["", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos", "seiscientos",
             "setecientos", "ochocientos", "novecientos"]


def _menor_mil(n):
    if n == 0:
        return ""
    if n == 100:
        return "cien"
    c, r = divmod(n, 100)
    partes = [_CENTENAS[c]] if c else []
    if r < 30:
        partes.append(_UNIDADES[r])
    else:
        d, u = divmod(r, 10)
        partes.append(_DECENAS[d] + (f" y {_UNIDADES[u]}" if u else ""))
    return " ".join(p for p in partes if p)


def numero_a_letras(n):
    """1500 -> 'mil quinientos'."""
    n = int(n)
    if n == 0:
        return "cero"
    millones, resto = divmod(n, 1_000_000)
    miles, unidades = divmod(resto, 1000)
    partes = []
    if millones:
        partes.append("un millón" if millones == 1 else f"{numero_a_letras(millones)} millones")
    if miles:
        partes.append("mil" if miles == 1 else f"{_menor_mil(miles)} mil")
    if unidades:
        partes.append(_menor_mil(unidades))
    texto = " ".join(partes)
    # Ante "dólares" se usa "un" y "veintiún" (ciento un dólares, veintiún mil dólares)
    texto = re.sub(r"\buno$", "un", texto).replace("veintiuno mil", "veintiún mil").replace("uno mil", "un mil")
    return re.sub(r"veintiuno$", "veintiún", texto)


def valor_en_letras(valor):
    """1500.5 -> 'MIL QUINIENTOS CON 50/100 DÓLARES DE LOS ESTADOS UNIDOS DE AMÉRICA'."""
    valor = float(valor or 0)
    entero = int(valor)
    centavos = int(round((valor - entero) * 100))
    if centavos == 100:
        entero, centavos = entero + 1, 0
    moneda = current_app.config.get("MONEDA_LETRAS", "DÓLARES DE LOS ESTADOS UNIDOS DE AMÉRICA")
    return f"{numero_a_letras(entero).upper()} CON {centavos:02d}/100 {moneda}"


def fecha_letras(f):
    return f"{f.day} de {MESES[f.month - 1]} de {f.year}" if f else ""


def fecha_formal(f):
    """'a los 20 días del mes de octubre del año dos mil veintiséis'."""
    if not f:
        return ""
    dia = "al primer día" if f.day == 1 else f"a los {f.day} días"
    return f"{dia} del mes de {MESES[f.month - 1]} del año {numero_a_letras(f.year).replace('veintiún', 'veintiuno')}"


# --------------------------------------------------------------------------
# Datos del caso
# --------------------------------------------------------------------------
def acuerdo_del_caso(operacion):
    from .models import Acuerdo

    return (Acuerdo.query.filter_by(operacion_id=operacion.id)
            .filter(Acuerdo.estado.in_(["vigente", "incumplido"]))
            .order_by(Acuerdo.fecha.desc(), Acuerdo.id.desc()).first())


def datos_del_caso(operacion, acuerdo=None, usuario=None):
    """Valores de todos los campos para una operación (y su acuerdo, si existe)."""
    socio = operacion.socio
    acuerdo = acuerdo or acuerdo_del_caso(operacion)
    resp = operacion.asignado_a or usuario
    cfg = current_app.config
    d = {
        "nombre": socio.nombre, "cedula": socio.cedula, "celular": socio.celular, "telefono": socio.telefono,
        "email": socio.email, "direccion": socio.direccion, "direccion_trabajo": socio.direccion_trabajo,
        "agencia": operacion.agencia or socio.agencia,
        "operacion": operacion.numero, "producto": operacion.producto,
        "tipo_cartera": "Judicial" if operacion.tipo_cartera == "judicial" else "Extrajudicial",
        "monto_original": dinero(operacion.monto_original), "saldo_capital": dinero(operacion.saldo_capital),
        "saldo_vencido": dinero(operacion.saldo_vencido), "saldo_total": dinero(operacion.saldo_total),
        "saldo_total_letras": valor_en_letras(operacion.saldo_total), "dias_mora": operacion.dias_mora or 0,
        "fecha_concesion": fecha_txt(operacion.fecha_concesion), "garante": operacion.garante,
        "fecha_proximo_pago": fecha_txt(operacion.fecha_proximo_pago), "valor_cuota": dinero(operacion.valor_cuota),
        "valor_vencido": dinero(operacion.saldo_vencido or operacion.valor_cuota),
        "cedula_garante": operacion.cedula_garante,
        "numero_juicio": operacion.numero_juicio, "juzgado": operacion.juzgado,
        "estado_procesal": operacion.estado_procesal,
        "fecha_hoy": fecha_txt(hoy()), "fecha_hoy_letras": fecha_letras(hoy()),
        "ciudad": cfg.get("CIUDAD", "Quito"), "institucion": cfg.get("NOMBRE_INSTITUCION", ""),
        "responsable": resp.nombre if resp else "", "responsable_email": resp.email if resp else "",
        "responsable_telefono": resp.telefono if resp else "",
        "fecha_hoy_formal": fecha_formal(hoy()), "acuerdo_fecha_formal": fecha_formal(acuerdo.fecha if acuerdo else hoy()),
    }
    from .models import Configuracion
    conf = Configuracion.valores()
    for clave, _, _ in CAMPOS_INSTITUCION:
        if conf.get(clave):
            d[clave] = conf[clave]
        d.setdefault(clave, "")
    pagos = []
    if acuerdo:
        cuotas = list(acuerdo.cuotas)
        entrada = sum((c.monto or 0) for c in cuotas if (c.descripcion or "") == "Entrada") or acuerdo.cuota_inicial or 0
        prox = acuerdo.proxima_cuota
        vencido = sum((c.pendiente or 0) for c in acuerdo.cuotas_vencidas)
        pagos = [(i, c.nombre, c.fecha_vencimiento, c.monto) for i, c in enumerate(cuotas, start=1)]
        d.update({
            "acuerdo_tipo": acuerdo.tipo_nombre, "acuerdo_fecha": fecha_txt(acuerdo.fecha),
            "acuerdo_total": dinero(acuerdo.monto_total), "acuerdo_total_letras": valor_en_letras(acuerdo.monto_total),
            "entrada": dinero(entrada), "entrada_letras": valor_en_letras(entrada), "numero_pagos": len(cuotas),
            "primera_fecha": fecha_txt(cuotas[0].fecha_vencimiento) if cuotas else "",
            "ultima_fecha": fecha_txt(cuotas[-1].fecha_vencimiento) if cuotas else "",
            "proxima_cuota_fecha": fecha_txt(prox.fecha_vencimiento) if prox else "",
            "proxima_cuota_valor": dinero(prox.pendiente) if prox else "",
            "valor_vencido_acuerdo": dinero(vencido), "saldo_acuerdo": dinero(acuerdo.saldo),
            "deuda_original": dinero(acuerdo.deuda_original), "deuda_original_letras": valor_en_letras(acuerdo.deuda_original),
            "valor_condonado": dinero(acuerdo.valor_condonado), "valor_condonado_letras": valor_en_letras(acuerdo.valor_condonado),
            "motivo_condonacion": acuerdo.motivo_condonacion,
        })
    d = {k: ("" if v is None else str(v)) for k, v in d.items()}
    d["_pagos"] = pagos
    return d


def campos_desconocidos(texto):
    return sorted({m.group(1) for m in CAMPO.finditer(texto or "")} - CLAVES)


def texto_del_modelo(plantilla):
    texto = (plantilla.asunto or "") + "\n" + (plantilla.contenido or "")
    if plantilla.archivo:
        try:
            from docx import Document as Docx
            doc = Docx(ruta_modelo(plantilla))
            partes = [p.text for p in doc.paragraphs]
            for t in doc.tables:
                partes += [c.text for f in t.rows for c in f.cells]
            texto += "\n" + "\n".join(partes)
        except Exception:
            pass
    return texto


def campos_a_pedir(plantilla):
    """Campos del modelo que no salen de la base de datos: se piden a quien genera el documento.
    Devuelve [(clave, etiqueta, ayuda, es_largo)] en el orden en que aparecen."""
    vistos, res = set(), []
    for m in CAMPO.finditer(texto_del_modelo(plantilla)):
        clave = m.group(1)
        if clave in CLAVES or clave == "tabla_pagos" or clave in vistos:
            continue
        vistos.add(clave)
        etiqueta, ayuda, largo = CAMPOS_A_PEDIR.get(clave, (clave.replace("_", " ").capitalize(), "", False))
        res.append((clave, etiqueta, ayuda, largo))
    return res


def _reemplazar(texto, datos, tabla_txt=None):
    def sub(m):
        clave = m.group(1)
        if clave == "tabla_pagos":
            return tabla_txt if tabla_txt is not None else _tabla_texto(datos["_pagos"])
        return datos.get(clave, m.group(0))
    return CAMPO.sub(sub, texto or "")


def _tabla_texto(pagos):
    if not pagos:
        return "(sin plan de pagos registrado)"
    return "\n".join(f"{i}. {nombre}: {fecha_txt(f)} — {dinero(v)}" for i, nombre, f, v in pagos)


# --------------------------------------------------------------------------
# Correo al socio
# --------------------------------------------------------------------------
def componer_correo(plantilla, operacion, usuario=None):
    """Devuelve (asunto, cuerpo_en_texto) con los campos ya reemplazados (el usuario aún puede editarlos)."""
    datos = datos_del_caso(operacion, usuario=usuario)
    return _reemplazar(plantilla.asunto or plantilla.nombre, datos), _reemplazar(plantilla.contenido, datos)


def texto_a_html(texto):
    """Convierte el cuerpo del correo (texto) a HTML sencillo. Las líneas de una tabla de pagos se respetan."""
    parrafos = [p for p in re.split(r"\n\s*\n", (texto or "").strip()) if p.strip()]
    html = "".join(f"<p style='margin:0 0 12px'>{escape(p).replace(chr(10), '<br>')}</p>" for p in parrafos)
    pie = escape(current_app.config.get("NOMBRE_INSTITUCION", ""))
    return (f"<div style='font-family:Arial,sans-serif;font-size:14px;color:#222;max-width:680px'>{html}"
            f"<p style='color:#888;font-size:12px;margin-top:24px'>{pie}</p></div>")


# --------------------------------------------------------------------------
# Documentos Word
# --------------------------------------------------------------------------
def _agregar_tabla(doc, pagos, despues_de=None):
    tabla = doc.add_table(rows=1, cols=4)
    try:
        tabla.style = "Table Grid"
    except Exception:  # el modelo Word del usuario puede no tener ese estilo
        pass
    for celda, txt in zip(tabla.rows[0].cells, ["N°", "Concepto", "Fecha de pago", "Valor"]):
        celda.text = txt
        for r in celda.paragraphs[0].runs:
            r.bold = True
    total = 0
    for i, nombre, f, v in pagos:
        fila = tabla.add_row().cells
        fila[0].text, fila[1].text, fila[2].text, fila[3].text = str(i), nombre, fecha_txt(f), dinero(v)
        total += float(v or 0)
    fila = tabla.add_row().cells
    fila[1].text, fila[3].text = "TOTAL", dinero(total)
    for r in fila[1].paragraphs[0].runs + fila[3].paragraphs[0].runs:
        r.bold = True
    if despues_de is not None:
        despues_de._p.addnext(tabla._tbl)
    return tabla


def _llenar_parrafo(p, datos):
    if "{{" not in p.text:
        return
    for run in p.runs:  # primero campo por campo, para conservar el formato de cada palabra
        if "{{" in run.text:
            run.text = _reemplazar(run.text, datos, tabla_txt=_tabla_texto(datos["_pagos"]))
    if "{{" in p.text and p.runs:  # el campo quedó partido entre varios "runs" de Word
        texto = _reemplazar(p.text, datos, tabla_txt=_tabla_texto(datos["_pagos"]))
        p.runs[0].text = texto
        for run in p.runs[1:]:
            run.text = ""


def _llenar_contenedor(cont, datos):
    for p in cont.paragraphs:
        _llenar_parrafo(p, datos)
    for t in cont.tables:
        for fila in t.rows:
            for celda in fila.cells:
                _llenar_contenedor(celda, datos)


def llenar_word(archivo, datos):
    """Llena un modelo Word (.docx). {{tabla_pagos}} solo en un párrafo se convierte en una tabla real."""
    from docx import Document as Docx

    doc = Docx(archivo)
    for p in list(doc.paragraphs):
        if p.text.strip() in ("{{tabla_pagos}}", "{{ tabla_pagos }}"):
            if datos["_pagos"]:
                _agregar_tabla(doc, datos["_pagos"], despues_de=p)
                for run in p.runs:
                    run.text = ""
    _llenar_contenedor(doc, datos)
    for seccion in doc.sections:
        for parte in (seccion.header, seccion.footer):
            _llenar_contenedor(parte, datos)
    return doc


def texto_a_word(titulo, texto, datos):
    """Crea un Word desde un modelo de texto. Una línea que empieza con '# ' es un título centrado."""
    from docx import Document as Docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    doc = Docx()
    estilo = doc.styles["Normal"]
    estilo.font.name, estilo.font.size = "Arial", Pt(11)
    logo = _ruta_logo()
    if logo:
        from docx.shared import Cm
        try:
            doc.sections[0].header.paragraphs[0].add_run().add_picture(logo, height=Cm(1.6))
        except Exception:  # imagen dañada: se genera igual, sin logo
            pass
    lineas = []
    for linea in (texto or "").splitlines():
        m = CAMPO.fullmatch(linea.strip())
        if m and m.group(1) != "tabla_pagos":
            valor = datos.get(m.group(1), "")
            if not str(valor).strip():
                continue  # campo opcional vacío: no deja una línea en blanco
            lineas.extend(str(valor).splitlines())  # textos largos con varios párrafos o tablas pegadas
        else:
            lineas.append(linea)
    i = 0
    while i < len(lineas):
        linea = lineas[i]
        limpia = linea.strip()
        if "\t" in linea:  # tabla pegada desde Excel: líneas seguidas con tabulaciones
            bloque = []
            while i < len(lineas) and "\t" in lineas[i]:
                bloque.append([c.strip() for c in lineas[i].split("\t")])
                i += 1
            _tabla_pegada(doc, bloque)
            continue
        i += 1
        if limpia in ("{{tabla_pagos}}", "{{ tabla_pagos }}"):
            if datos["_pagos"]:
                _agregar_tabla(doc, datos["_pagos"])
            else:
                doc.add_paragraph("(sin plan de pagos registrado)")
            continue
        if limpia.startswith("# "):
            p = doc.add_paragraph()
            r = p.add_run(_reemplazar(limpia[2:], datos).upper())
            r.bold, r.font.size = True, Pt(13)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            continue
        p = doc.add_paragraph(_reemplazar(linea, datos))
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    return doc


def _ruta_logo():
    from .models import Configuracion

    reg = db.session.get(Configuracion, "logo_archivo")
    if reg and reg.valor:
        ruta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_logo", reg.valor)
        return ruta if os.path.exists(ruta) else None
    return None


def _tabla_pegada(doc, filas):
    from docx.shared import Pt

    columnas = max(len(f) for f in filas)
    tabla = doc.add_table(rows=0, cols=columnas)
    try:
        tabla.style = "Table Grid"
    except Exception:
        pass
    for n, fila in enumerate(filas):
        celdas = tabla.add_row().cells
        for j in range(columnas):
            celdas[j].text = fila[j] if j < len(fila) else ""
            for r in celdas[j].paragraphs[0].runs:
                r.font.size = Pt(8)
                r.bold = n == 0 or fila[0].upper().startswith("TOTAL")
    return tabla


def ruta_modelo(plantilla):
    return os.path.join(current_app.config["UPLOAD_FOLDER"], "_modelos", plantilla.archivo)


def generar_documento(plantilla, operacion, usuario, acuerdo=None, extra=None):
    """Genera el Word con los datos del caso, lo guarda en la ficha del socio y devuelve el Documento.
    `extra` trae los campos que el usuario escribió al generar (antecedentes, estado civil…)."""
    datos = datos_del_caso(operacion, acuerdo=acuerdo, usuario=usuario)
    for clave, valor in (extra or {}).items():
        datos[clave] = (valor or "").strip()
    if plantilla.archivo:
        doc = llenar_word(ruta_modelo(plantilla), datos)
    else:
        doc = texto_a_word(plantilla.nombre, plantilla.contenido, datos)
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], str(operacion.socio_id))
    os.makedirs(carpeta, exist_ok=True)
    interno = f"{uuid.uuid4().hex}.docx"
    ruta = os.path.join(carpeta, interno)
    doc.save(ruta)
    acuerdo = acuerdo or acuerdo_del_caso(operacion)
    nombre_archivo = re.sub(r"[^\w\- ]", "", f"{plantilla.nombre} {operacion.socio.cedula}").strip() + ".docx"
    tipo_doc = {"acta": "Acta transaccional", "acuerdo": "Acuerdo de pago firmado"}.get(plantilla.tipo, "Notificación")
    registro = Documento(origen="generado", socio_id=operacion.socio_id, operacion_id=operacion.id,
                         acuerdo_id=acuerdo.id if acuerdo and plantilla.tipo in ("acta", "acuerdo") else None,
                         usuario_id=usuario.id, tipo=tipo_doc, descripcion=f"Generado con el modelo «{plantilla.nombre}»",
                         nombre_original=nombre_archivo, archivo=interno, tamano=os.path.getsize(ruta))
    db.session.add(registro)
    return registro


def ejemplo_word(plantilla):
    """Word con el texto del modelo (con los campos sin llenar) para editarlo en Word y volver a subirlo."""
    from docx import Document as Docx

    doc = Docx()
    for linea in (plantilla.contenido or "").splitlines():
        doc.add_paragraph(linea[2:].upper() if linea.startswith("# ") else linea)
    salida = io.BytesIO()
    doc.save(salida)
    salida.seek(0)
    return salida


def modelos_para(tipo_cartera, tipos):
    return [p for p in Plantilla.query.filter(Plantilla.activo.is_(True), Plantilla.tipo.in_(tipos))
            .order_by(Plantilla.tipo, Plantilla.nombre) if p.aplica_a(tipo_cartera)]


# --------------------------------------------------------------------------
# Modelos que vienen de fábrica (el administrador los puede cambiar o desactivar)
# --------------------------------------------------------------------------
MODELOS_BASE = [
    ("Acta transaccional con procurador judicial (reclamo / restitución)", "acta", "todas", None, """# Acta transaccional

En {{ciudad}}, {{acuerdo_fecha_formal}}, comparecen a la celebración de la presente Acta Transaccional, por una parte, el {{procurador_titulo}} {{procurador_nombre}}, con cédula de ciudadanía número {{procurador_cedula}}, {{procurador_datos}}, con matrícula profesional número {{procurador_matricula}}, en mi calidad de Procurador Judicial del {{gerente_titulo}} {{gerente_nombre}}, con cédula de ciudadanía No. {{gerente_cedula}}, {{gerente_datos}}, Gerente General de la {{institucion}}, con número de RUC {{institucion_ruc}}, con domicilio principal en {{institucion_domicilio}}, con correo electrónico {{procurador_email}}, de conformidad a la escritura de Procuración Judicial que en copia certificada se adjunta; y, por otra parte, {{tratamiento_socio}} {{nombre}}, con cédula de ciudadanía número {{cedula}}, estado civil {{estado_civil_socio}}, de {{edad_socio}} años de edad, de ocupación {{ocupacion_socio}}, residente y domiciliado(a) en {{direccion}}, con correo electrónico {{email}}; las partes hábiles para contratar y contraer obligaciones, comparecen libre y voluntariamente y convienen:

PRIMERA. – ANTECEDENTES:
{{antecedentes}}

SEGUNDA. – CONTROVERSIA:
{{controversia}}

TERCERA. – CONVENIO: De conformidad con lo expuesto en los antecedentes, las partes convienen lo siguiente:

3.1 Reconocimiento de la deuda y liquidación:
{{liquidacion}}
CAPITAL INSOLUTO RECONOCIDO: {{deuda_original}} ({{deuda_original_letras}}).
{{condiciones_especiales}}

3.2 Forma de pago:
El/la socio(a) {{nombre}} se obliga a cancelar la suma de {{acuerdo_total}} ({{acuerdo_total_letras}}), conforme a la siguiente tabla de pagos:
{{tabla_pagos}}
{{forma_de_pago_detalle}}

3.3 Incumplimiento:
En caso de incumplimiento en el pago de una o más de las cuotas señaladas en el numeral 3.2, dentro de los plazos establecidos, la Cooperativa podrá declarar de plazo vencido la totalidad de la obligación reconocida en el numeral 3.1 y exigirla de manera inmediata y en su integridad, sin necesidad de requerimiento o declaración judicial previa. Los valores abonados hasta la fecha del incumplimiento se considerarán abono parcial a la deuda total, imputándose conforme a la prelación establecida en el artículo 1611 del Código Civil, esto es, primero a gastos, luego a intereses y finalmente a capital. En tal caso, la Cooperativa queda facultada para iniciar de inmediato el procedimiento de ejecución correspondiente, de conformidad con lo establecido en la cláusula SEXTA de la presente Acta.
Asimismo, en caso de incumplimiento de una o más cuotas, la Cooperativa podrá cobrar el interés por mora conforme a la tasa máxima establecida por el Banco Central del Ecuador, así como el cargo por gestión de cobranza, de acuerdo con la Resolución No. 515-2019-F de 30 de mayo de 2019, expedida por la entonces Junta de Política y Regulación Monetaria y Financiera, actualmente Junta de Política y Regulación Financiera y Monetaria, o la norma que la sustituya.

CUARTA. – NOTIFICACIONES: Para efectos de notificaciones derivadas del presente acuerdo, las partes señalan como direcciones electrónicas válidas y suficientes: por la Cooperativa, {{institucion_correos_notificacion}}; por el/la socio(a), {{email}}.

QUINTA. – CITACIONES: Para efectos de citaciones derivadas de la ejecución, interpretación o cumplimiento del presente acuerdo, el/la socio(a) señala como dirección electrónica válida y suficiente: {{email}}, aceptando que cualquier citación remitida a dicha dirección surtirá plenos efectos legales.

SEXTA. – TÍTULO DE EJECUCIÓN: La presente Acta Transaccional, suscrita libre y voluntariamente por las partes, deberá ser considerada título de ejecución, de conformidad con lo dispuesto en el artículo 363 numeral 7 del Código Orgánico General de Procesos (COGEP). En consecuencia, ante la falta de pago de las obligaciones asumidas en este acuerdo, la Cooperativa queda facultada para iniciar el correspondiente procedimiento de ejecución.

SÉPTIMA. – ACEPTACIÓN Y FIRMA: Las partes, luego de haber leído íntegramente el contenido de la presente Acta, manifiestan su conformidad plena con cada una de sus cláusulas, y la suscriben en unidad de acto, en la ciudad de {{ciudad}}, {{acuerdo_fecha_formal}}.



{{procurador_titulo}} {{procurador_nombre}}
Procurador Judicial
Mat. {{procurador_matricula}}



{{nombre}}
C.C. {{cedula}}"""),
    ("Acta transaccional (modelo base)", "acta", "todas", None, """# Acta transaccional

En la ciudad de {{ciudad}}, a {{fecha_hoy_letras}}, comparecen por una parte la {{institucion}}, y por otra parte el/la señor(a) {{nombre}}, con cédula de ciudadanía N° {{cedula}}, domiciliado(a) en {{direccion}}, quienes de manera libre y voluntaria celebran la presente acta transaccional al tenor de las siguientes cláusulas:

PRIMERA. ANTECEDENTES: El/la socio(a) mantiene con la cooperativa la operación de crédito N° {{operacion}}, que a la fecha registra un saldo total de {{saldo_total}} ({{saldo_total_letras}}) y {{dias_mora}} días de mora.

SEGUNDA. TRANSACCIÓN: Las partes acuerdan que el/la socio(a) pagará la suma de {{acuerdo_total}} ({{acuerdo_total_letras}}), conforme al siguiente plan de pagos:

{{tabla_pagos}}

TERCERA. INCUMPLIMIENTO: El incumplimiento de cualquiera de los pagos dará derecho a la cooperativa a dar por terminada la presente transacción y continuar con las acciones legales por el saldo total adeudado.

CUARTA. ACEPTACIÓN: Las partes aceptan el contenido de la presente acta y para constancia firman en unidad de acto.



______________________________            ______________________________
{{nombre}}                                          {{institucion}}
C.C. {{cedula}}"""),
    ("Acuerdo de pago (modelo base)", "acuerdo", "todas", None, """# Convenio de pago

{{ciudad}}, {{fecha_hoy_letras}}

Yo, {{nombre}}, con cédula N° {{cedula}}, socio(a) de la {{institucion}}, reconozco adeudar en la operación N° {{operacion}} un saldo de {{saldo_total}} y me comprometo a pagar {{acuerdo_total}} ({{acuerdo_total_letras}}) en las siguientes fechas y valores:

{{tabla_pagos}}

Declaro conocer que, si no cumplo con cualquiera de estos pagos, la cooperativa podrá iniciar o continuar las acciones de cobro que correspondan.



______________________________
{{nombre}}
C.C. {{cedula}}"""),
    ("Notificación de cobro extrajudicial", "notificacion", "extrajudicial", None, """# Notificación de cobro

{{ciudad}}, {{fecha_hoy_letras}}

Señor(a)
{{nombre}}
C.C. {{cedula}}
{{direccion}}

De nuestras consideraciones:

Le recordamos que su crédito N° {{operacion}} registra {{dias_mora}} días de atraso, con un valor vencido de {{saldo_vencido}} y un saldo total de {{saldo_total}}.

Le invitamos a acercarse a nuestras oficinas o a comunicarse con {{responsable}} ({{responsable_telefono}}) para regularizar su situación o acordar un plan de pagos, y así evitar acciones judiciales.

Atentamente,

{{institucion}}"""),
    ("Recordatorio preventivo de pago", "correo", "todas", "Recordatorio de pago - {{institucion}}", """Estimado(a) {{nombre}}:

Le recordamos que su próximo pago de {{proxima_cuota_valor}} vence el {{proxima_cuota_fecha}} (operación {{operacion}}).

Pagar a tiempo le permite mantener su buen historial crediticio. Si ya realizó el pago, por favor omita este mensaje.

Atentamente,
{{responsable}}
{{institucion}}"""),
    ("Aviso de valores vencidos", "correo", "todas", "Su crédito {{operacion}} registra valores vencidos", """Estimado(a) {{nombre}}:

Su crédito N° {{operacion}} registra {{dias_mora}} días de atraso y un valor vencido de {{saldo_vencido}}.

Le invitamos a ponerse al día o a comunicarse con nosotros para acordar una solución de pago. Puede responder a este correo o llamar a {{responsable}} al {{responsable_telefono}}.

Atentamente,
{{institucion}}"""),
    ("Recordatorio de acuerdo de pago", "correo", "todas", "Su acuerdo de pago: próximo pago {{proxima_cuota_fecha}}", """Estimado(a) {{nombre}}:

Le recordamos los pagos de su {{acuerdo_tipo}} de la operación {{operacion}}:

{{tabla_pagos}}

Próximo pago: {{proxima_cuota_valor}} el {{proxima_cuota_fecha}}. Valor atrasado a la fecha: {{valor_vencido_acuerdo}}.

Cumplir el acuerdo evita que se reanuden las acciones de cobro.

Atentamente,
{{responsable}}
{{institucion}}"""),
    ("WhatsApp: recordatorio de cuota", "whatsapp", "todas", None,
     "Buenos días, {{nombre}}. Le saluda {{responsable}} de {{institucion}}. Le recordamos que su cuota de "
     "{{proxima_cuota_valor}} vence el {{proxima_cuota_fecha}}. Si ya pagó, por favor omita este mensaje. Gracias."),
    ("WhatsApp: aviso de valores vencidos", "whatsapp", "extrajudicial", None,
     "Buenos días, {{nombre}}. Le saluda {{responsable}} de {{institucion}}. Su operación {{operacion}} registra "
     "{{dias_mora}} días de atraso. Queremos ayudarle a ponerse al día: responda este mensaje o comuníquese al "
     "{{responsable_telefono}} para conversar sobre opciones de pago. Si ya pagó, por favor omita este mensaje."),
]


def cargar_modelos_base():
    """Agrega los modelos de fábrica que falten (por nombre). No cambia los que el administrador editó."""
    existentes = {p.nombre for p in Plantilla.query.with_entities(Plantilla.nombre)}
    for nombre, tipo, cartera, asunto, contenido in MODELOS_BASE:
        if nombre not in existentes:
            db.session.add(Plantilla(nombre=nombre, tipo=tipo, cartera=cartera, asunto=asunto, contenido=contenido))
    db.session.commit()


def enviar_al_socio(operacion, asunto, cuerpo, usuario, para=None, clave=None):
    """Envía un correo al socio y lo deja en el historial de gestiones. Devuelve el registro EnvioCorreo."""
    from .correo import enviar, remitente_de
    from .servicios import registrar_gestion

    from .cumplimiento import verificar_contacto
    from .models import EnvioCorreo

    para = (para or operacion.socio.email or "").strip()
    problemas = verificar_contacto(operacion.socio, "correo", ahora(), "titular")
    if problemas:  # LODC art. 49 / norma SPDP: no se envía, queda constancia del motivo
        reg = EnvioCorreo(destinatario=para[:300], asunto=asunto[:300], tipo="socio", clave=clave,
                          estado="norma", detalle=("No enviado por la norma de contacto: " + " ".join(problemas))[:500],
                          socio_id=operacion.socio_id)
        db.session.add(reg)
        return reg
    reg = enviar([para] if para else [], asunto, texto_a_html(cuerpo), "socio", clave=clave, usuario=None,
                 remitente=remitente_de(operacion, usuario))
    reg.socio_id = operacion.socio_id
    if reg.estado == "sin_correo":
        reg.detalle = "El socio no tiene correo registrado."
    if reg.estado == "enviado":
        registrar_gestion(operacion, usuario, categoria="prejudicial", tipo="Correo electrónico",
                          resultado="Notificación enviada", contacto=para[:150], medio="correo",
                          interlocutor="titular", fecha_contacto=ahora(),
                          observacion=f"Asunto: {asunto}\n\n{cuerpo}"[:4000])
    return reg
