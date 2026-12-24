"""Demandas masivas con Excel de ida y vuelta (acordado con José, 20-12-2026).

1. Se descarga en Excel la lista de candidatos: vencidos y castigados sin número de juicio de la cartera del
   usuario, con el procedimiento que sugiere la regla de los 5 años y columnas en blanco para completar.
2. Se trabaja el Excel (se quitan casos, se agregan datos que el CRM no tiene) y se sube como un LOTE:
   un solo procedimiento y un solo modelo (el predeterminado o un Word propio con campos {{...}}).
   Basta una columna con cédula o número de operación.
3. Mezcla de datos: los saldos y los datos del socio salen del CRM el día en que se genera (José actualiza el
   CRM a diario y el Excel puede tener días). El Excel solo completa lo que el CRM no tiene y agrega campos.
4. Vista previa con semáforo: verde (lista), amarillo (se genera con datos por completar o con avisos),
   rojo (queda fuera: no está en su cartera, no está vencida ni castigada, ya tiene juicio o ya tiene demanda).
5. Se genera un ZIP con un Word por socio y un Excel de resumen. Cada socio queda con su documento y la gestión
   «Demanda generada · Por presentar». Después se suben los números de juicio con otro Excel.
Las masivas van sin medida cautelar y con un solo demandado (el socio).
"""
import io
import json
import os
import re
import secrets
import uuid
import zipfile
from datetime import timedelta

from flask import abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, or_

from . import exportar, riesgo
from .auth import operaciones_visibles, puede_ver_operacion
from .demandas import (DOCUMENTOS_BASE, ESTADOS_DEMANDABLES, _exigir_rol, _valor_conf, bp, datos_demanda,
                       es_demandable, estado_de, nombre_documento, redactar, sugerir_procedimiento)
from .documentos import (CAMPO, CLAVES, datos_del_caso, fecha_letras, llenar_word, ruta_modelo, texto_del_modelo,
                         valor_en_letras)
from .models import (PROCEDIMIENTOS_DEMANDA, Carga, Configuracion, Demanda, Documento, LoteDemanda, Operacion,
                     Plantilla, Socio, db)
from .reclamos import bloqueo_demanda
from .registro import aplicar_datos_juicio
from .servicios import registrar_gestion
from .utils import a_decimal, a_fecha, auditar, dinero, fecha_txt, hoy, limpiar_cedula, limpiar_texto, normalizar

MAX_FILAS = 500
# Documento que sustenta el lote cuando no se elige uno (según el procedimiento).
DOCUMENTO_POR_DEFECTO = {"ejecutivo": "pagare", "ordinario": "pagare_prescrito", "monitorio": "contrato"}

# Encabezados del Excel que el sistema reconoce (normalizados) → campo de la demanda.
ALIAS = {
    "cedula": ["cedula", "identificacion", "cedula_socio", "ci", "cedula_de_identidad", "cedula_ruc"],
    "operacion": ["operacion", "numero_de_operacion", "numero_operacion", "nro_operacion", "no_operacion", "credito",
                  "numero_de_credito"],
    "cuenta": ["cuenta", "cuenta_de_ahorros", "numero_de_cuenta", "cuenta_ahorros"],
    "tasa": ["tasa", "tasa_de_interes", "tasa_efectiva", "tasa_de_interes_efectiva"],
    "plazo_cuotas": ["numero_de_cuotas", "plazo", "plazo_cuotas", "cuotas", "numero_cuotas"],
    "cuotas_pagadas": ["cuotas_pagadas"],
    "dividendo_mora": ["dividendo_en_mora", "dividendo_mora", "primer_dividendo_impago", "dividendo"],
    "primera_cuota": ["primera_cuota", "fecha_primera_cuota"],
    "ultima_cuota": ["ultima_cuota", "fecha_ultima_cuota", "vencimiento_plazo_original", "fecha_vencimiento",
                     "vencimiento"],
    "fecha_mora": ["fecha_mora", "fecha_dividendo_mora", "fecha_de_mora", "fecha_del_dividendo_en_mora"],
    "fecha_desembolso": ["fecha_desembolso", "fecha_de_desembolso", "fecha_concesion", "fecha_de_concesion"],
    "unidad_judicial": ["unidad_judicial", "juzgado", "unidad_judicial_competente"],
    "email_citacion": ["correo", "email", "correo_citacion", "correo_de_citacion", "correo_electronico"],
    "direccion_citacion": ["direccion", "direccion_domicilio", "direccion_de_citacion", "domicilio"],
    "monto": ["monto", "monto_concedido", "monto_original"],
    "capital": ["saldo_capital", "capital", "capital_vencido"],
    "cuantia": ["saldo_total", "cuantia", "total_a_cancelar", "totalacancelar"],
    "numero_juicio": ["numero_juicio", "numero_de_juicio", "n_juicio", "no_juicio", "juicio", "numero_de_proceso",
                      "n_proceso", "proceso"],
    "procedimiento": ["procedimiento", "tipo_proceso", "tipo_de_proceso"],
}
_DE_ALIAS = {a: campo for campo, lista in ALIAS.items() for a in lista}
# Datos que manda el CRM (más actualizados); el Excel solo los completa si el CRM no los tiene.
MANDA_CRM = ("monto", "capital", "cuantia", "email_citacion", "direccion_citacion", "fecha_desembolso", "ultima_cuota")
# Datos que la demanda predeterminada necesita y que el CRM normalmente no tiene.
NECESARIOS = {"cuenta": "cuenta de ahorros", "tasa": "tasa de interés", "plazo_cuotas": "número de cuotas",
              "cuotas_pagadas": "cuotas pagadas", "dividendo_mora": "dividendo en mora", "primera_cuota": "primera cuota",
              "unidad_judicial": "unidad judicial"}
CAMPOS_FECHA = ("primera_cuota", "ultima_cuota", "fecha_mora", "fecha_desembolso")


# --------------------------------------------------------------------------
# Lectura del Excel
# --------------------------------------------------------------------------
def _texto(valor):
    from datetime import date, datetime

    if valor is None:
        return ""
    if isinstance(valor, datetime):
        return valor.strftime("%d/%m/%Y")
    if isinstance(valor, date):
        return valor.strftime("%d/%m/%Y")
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return " ".join(str(valor).split())


def leer_casos(archivo):
    """Lee el Excel del lote. Devuelve (filas, columnas_extra). Cada fila: dict campo → texto.
    Basta una columna de cédula o de número de operación; las demás columnas se guardan con su nombre."""
    nombre = (getattr(archivo, "filename", "") or "").lower()
    if nombre.endswith(".csv"):
        import csv

        contenido = archivo.read().decode("utf-8-sig", errors="replace")
        separador = ";" if contenido.count(";") > contenido.count(",") else ","
        tabla = list(csv.reader(io.StringIO(contenido), delimiter=separador))
    else:
        try:
            wb = load_workbook(archivo, read_only=True, data_only=True)
        except Exception:
            raise ValueError("No se pudo leer el archivo. Suba un Excel (.xlsx) o un CSV.")
        hoja = wb.worksheets[0]
        tabla = [list(f) for f in hoja.iter_rows(values_only=True)]
    fila_enc = None
    for i, fila in enumerate(tabla[:15]):
        claves = {_DE_ALIAS.get(normalizar(c)) for c in fila if c is not None}
        if "cedula" in claves or "operacion" in claves:
            fila_enc = i
            break
    if fila_enc is None:
        raise ValueError("El Excel debe tener una columna «Cédula» o «Número de operación».")
    encabezados = []
    extras = []
    for c in tabla[fila_enc]:
        n = normalizar(c)
        campo = _DE_ALIAS.get(n, n)
        encabezados.append(campo)
        if n and campo == n and n not in ALIAS:
            extras.append(n)
    filas = []
    for fila in tabla[fila_enc + 1:]:
        d = {}
        for campo, valor in zip(encabezados, fila):
            if campo and campo not in d:
                d[campo] = _texto(valor)
        if not (d.get("cedula") or d.get("operacion")):
            continue
        filas.append(d)
    if not filas:
        raise ValueError("El Excel no tiene socios/clientes (filas con cédula o número de operación).")
    if len(filas) > MAX_FILAS:
        raise ValueError(f"El Excel tiene {len(filas)} filas. Suba lotes de hasta {MAX_FILAS}.")
    return filas, extras


# --------------------------------------------------------------------------
# Datos de cada caso: CRM primero, el Excel completa
# --------------------------------------------------------------------------
def _formulario(op, fila, procedimiento, base, otro=""):
    """Arma los datos de la demanda de una operación como si se llenara el formulario individual."""
    conf = Configuracion.valores()
    socio = op.socio
    crm = {
        "unidad_judicial": _valor_conf(conf, "demanda_unidad_judicial"),
        "email_citacion": socio.email or "", "direccion_citacion": socio.direccion or "",
        "monto": op.monto_original, "capital": op.saldo_capital, "cuantia": op.saldo_total,
        "fecha_desembolso": op.fecha_concesion, "ultima_cuota": op.fecha_vencimiento,
        "fecha_mora": hoy() - timedelta(days=op.dias_mora) if op.dias_mora else None,
    }
    avisos = []
    form = {}
    for campo in set(crm) | set(NECESARIOS) | {"fecha_mora"}:
        valor_crm, valor_xls = crm.get(campo), (fila.get(campo) or "").strip()
        if valor_crm not in (None, "", 0):
            form[campo] = valor_crm.isoformat() if hasattr(valor_crm, "isoformat") else str(valor_crm)
            if valor_xls and campo in ("capital", "cuantia"):
                try:
                    distinto = abs(float(a_decimal(valor_xls)) - float(valor_crm)) >= 0.01
                except (ValueError, TypeError):
                    distinto = False
                if distinto:
                    avisos.append(f"{'Saldo total' if campo == 'cuantia' else 'Capital'} en el Excel {valor_xls}; "
                                  f"se usa el del CRM {dinero(valor_crm)}.")
        else:
            form[campo] = valor_xls
    for campo in CAMPOS_FECHA:  # el Excel trae fechas como dd/mm/aaaa
        try:
            f = a_fecha(form.get(campo))
        except ValueError:
            avisos.append(f"Fecha no válida en «{campo}»: {form.get(campo)}.")
            f = None
        form[campo] = f.isoformat() if f else ""
    form["citacion"] = "electronica" if form.get("email_citacion") else "domicilio"
    form["procedimiento"] = procedimiento
    form["garantia"], form["medida"] = "ninguna", "ninguna"
    form["documento"], form["documento_otro"] = base, otro or ""
    return form, avisos


def datos_word_propio(op, form, fila, procedimiento):
    """Campos para un modelo Word subido por el usuario: los de siempre ({{nombre}}, {{cedula}}…), los de la demanda
    y cada columna del Excel con su nombre."""
    datos = datos_del_caso(op, usuario=current_user)
    extra = {
        "procedimiento": PROCEDIMIENTOS_DEMANDA[procedimiento].split(" (")[0],
        "unidad_judicial": form.get("unidad_judicial", ""), "correo_citacion": form.get("email_citacion", ""),
        "direccion_citacion": form.get("direccion_citacion", ""), "cuenta": form.get("cuenta", ""),
        "tasa": form.get("tasa", ""), "numero_cuotas": form.get("plazo_cuotas", ""),
        "cuotas_pagadas": form.get("cuotas_pagadas", ""), "dividendo_mora": form.get("dividendo_mora", ""),
    }
    for campo in CAMPOS_FECHA:
        f = a_fecha(form.get(campo)) if form.get(campo) else None
        extra[campo] = fecha_letras(f) if f else ""
    for campo, nombre in (("monto", "monto"), ("capital", "capital_vencido"), ("cuantia", "cuantia")):
        valor = a_decimal(form.get(campo)) if form.get(campo) else None
        extra[nombre] = dinero(valor) if valor is not None else ""
        extra[f"{nombre}_letras"] = valor_en_letras(valor) if valor is not None else ""
    datos.update(extra)
    for clave, valor in fila.items():  # columnas del Excel: completan, no reemplazan lo del CRM
        if clave not in ("cedula", "operacion") and not datos.get(clave):
            datos[clave] = valor
    return datos


CAMPOS_DEMANDA_WORD = ["procedimiento", "unidad_judicial", "correo_citacion", "direccion_citacion", "cuenta", "tasa",
                       "numero_cuotas", "cuotas_pagadas", "dividendo_mora", "primera_cuota", "ultima_cuota", "fecha_mora",
                       "fecha_desembolso", "monto", "monto_letras", "capital_vencido", "capital_vencido_letras", "cuantia",
                       "cuantia_letras"]


def campos_del_modelo(plantilla):
    return list(dict.fromkeys(m.group(1) for m in CAMPO.finditer(texto_del_modelo(plantilla))))


# --------------------------------------------------------------------------
# Revisión del lote (semáforo)
# --------------------------------------------------------------------------
def _buscar(fila, visibles):
    ops = []
    if fila.get("operacion"):
        op = Operacion.query.filter_by(numero=fila["operacion"]).first()
        ops = [op] if op else []
    elif fila.get("cedula"):
        ced = limpiar_cedula(fila["cedula"])
        ops = Operacion.query.join(Socio).filter(Socio.cedula == ced, Operacion.estado == "activa").all()
    if not ops:
        return [], "No está en el CRM."
    mias = [o for o in ops if puede_ver_operacion(current_user, o)]
    if not mias:
        return [], "No está en su cartera asignada."
    return mias, None


def revisar_lote(filas, procedimiento, base, plantilla, otro=""):
    """Devuelve la lista de casos con su color (verde, amarillo, rojo) y sus notas."""
    campos_modelo = campos_del_modelo(plantilla) if plantilla else []
    con_demanda = {x for (x,) in db.session.query(Demanda.operacion_id)}
    casos, vistas = [], set()
    for n, fila in enumerate(filas, start=1):
        ops, error = _buscar(fila, None)
        if error:
            casos.append({"n": n, "color": "rojo", "cedula": fila.get("cedula") or "", "nombre": "",
                          "operacion": fila.get("operacion") or "", "notas": [error], "fila": fila})
            continue
        for op in ops:
            caso = {"n": n, "op_id": op.id, "cedula": op.socio.cedula, "nombre": op.socio.nombre, "operacion": op.numero,
                    "estado": riesgo.NOMBRES_ESTADO.get(estado_de(op), ""), "saldo": float(op.saldo_total or 0),
                    "fila": fila, "notas": [], "color": "verde"}
            if op.id in vistas:
                caso.update(color="rojo", notas=["Repetida en el Excel."])
            elif not es_demandable(op):
                caso.update(color="rojo", notas=[f"Está {caso['estado'].lower() or 'activa'}: solo vencidas o castigadas."])
            elif op.numero_juicio:
                caso.update(color="rojo", notas=[f"Ya tiene el juicio N° {op.numero_juicio}."])
            elif op.id in con_demanda:
                caso.update(color="rojo", notas=["Ya tiene una demanda generada."])
            elif bloqueo_demanda(op):
                caso.update(color="rojo", notas=[bloqueo_demanda(op)])
            vistas.add(op.id)
            if caso["color"] == "rojo":
                casos.append(caso)
                continue
            form, avisos = _formulario(op, fila, procedimiento, base, otro)
            caso["notas"] += avisos
            sugerido, motivo = sugerir_procedimiento(op.fecha_vencimiento, base, op.saldo_total)
            if sugerido != procedimiento:
                caso["notas"].append(f"La regla sugiere {sugerido}: {motivo}")
            if plantilla:
                datos = datos_word_propio(op, form, fila, procedimiento)
                faltan = [c for c in campos_modelo if c != "tabla_pagos" and not str(datos.get(c, "")).strip()]
            else:
                faltan = [nombre for campo, nombre in NECESARIOS.items() if not form.get(campo)]
                if not form.get("email_citacion") and not form.get("direccion_citacion"):
                    faltan.append("correo o dirección de citación")
            if faltan:
                caso["notas"].append("Por completar en el Word: " + ", ".join(faltan) + ".")
            if caso["notas"]:
                caso["color"] = "amarillo"
            casos.append(caso)
    return casos


def _carpeta_lotes():
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_lotes")
    os.makedirs(carpeta, exist_ok=True)
    return carpeta


def _fecha_corte():
    return db.session.query(func.max(Carga.fecha)).scalar()


# --------------------------------------------------------------------------
# Pantallas
# --------------------------------------------------------------------------
@bp.route("/masivas/candidatos")
@login_required
def candidatos():
    """Excel de partida: vencidos y castigados sin número de juicio de la cartera del usuario."""
    _exigir_rol()
    q = (operaciones_visibles(current_user).filter(Operacion.estado == "activa")
         .filter(or_(Operacion.numero_juicio.is_(None), Operacion.numero_juicio == ""))
         .filter(or_(Operacion.estado_cartera.in_(ESTADOS_DEMANDABLES), Operacion.dias_mora > 180)))
    con_demanda = {x for (x,) in db.session.query(Demanda.operacion_id)}
    filas = []
    for op in q.join(Socio).order_by(Socio.nombre):
        if not es_demandable(op) or op.id in con_demanda or bloqueo_demanda(op):
            continue
        sugerido, motivo = sugerir_procedimiento(op.fecha_vencimiento, True, op.saldo_total)
        filas.append([op.socio.cedula, op.socio.nombre, op.numero, op.producto or "", op.agencia or "",
                      riesgo.NOMBRES_ESTADO.get(estado_de(op), ""), op.dias_mora or 0, op.fecha_vencimiento,
                      op.saldo_capital, op.saldo_total, sugerido, motivo, "", "", "", "", "", "", "", ""])
    return exportar.excel("candidatos_demanda", "Candidatos", [
        "Cédula", "Nombre", "Operación", "Producto", "Agencia", "Estado", "Días mora", "Vencimiento plazo original",
        "Saldo capital", "Saldo total", "Procedimiento sugerido (si hay pagaré)", "Motivo", "Cuenta de ahorros",
        "Tasa de interés", "Número de cuotas", "Cuotas pagadas", "Dividendo en mora", "Fecha primera cuota",
        "Fecha mora", "Unidad judicial"], filas)


@bp.route("/masivas/revisar", methods=["POST"])
@login_required
def revisar():
    _exigir_rol()
    procedimiento = request.form.get("procedimiento")
    if procedimiento not in PROCEDIMIENTOS_DEMANDA:
        flash("Elija el procedimiento del lote.", "danger")
        return redirect(url_for("demandas.inicio", _anchor="masivas"))
    base = request.form.get("documento") or request.form.get("base")
    base = base if base in DOCUMENTOS_BASE else DOCUMENTO_POR_DEFECTO[procedimiento]
    otro = (limpiar_texto(request.form.get("documento_otro")) or "")[:200] if base == "otro" else ""
    if base == "otro" and not otro:
        flash("Escriba cuál es el documento que sustenta las demandas del lote.", "danger")
        return redirect(url_for("demandas.inicio", _anchor="masivas"))
    try:
        plantilla = _modelo_del_formulario(procedimiento)
        archivo = request.files.get("excel")
        if not archivo or not archivo.filename:
            raise ValueError("Suba el Excel con los socios/clientes (al menos la columna Cédula o Número de operación).")
        filas, extras = leer_casos(archivo)
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "danger")
        return redirect(url_for("demandas.inicio", _anchor="masivas"))
    db.session.commit()  # el modelo Word subido queda guardado aunque no se genere el lote
    casos = revisar_lote(filas, procedimiento, base, plantilla, otro)
    token = secrets.token_urlsafe(16)
    with open(os.path.join(_carpeta_lotes(), f"revision_{token}.json"), "w", encoding="utf-8") as fh:
        json.dump({"usuario_id": current_user.id, "procedimiento": procedimiento, "base": base, "otro": otro,
                   "plantilla_id": plantilla.id if plantilla else None, "archivo": request.files["excel"].filename,
                   "filas": filas}, fh, ensure_ascii=False)
    desconocidos = []
    if plantilla:
        conocidos = CLAVES | set(CAMPOS_DEMANDA_WORD) | {"tabla_pagos"} | set(extras)
        desconocidos = [c for c in campos_del_modelo(plantilla) if c not in conocidos]
    cuenta = {c: sum(1 for x in casos if x["color"] == c) for c in ("verde", "amarillo", "rojo")}
    return render_template("demandas/revisar.html", casos=casos, cuenta=cuenta, token=token, procedimiento=procedimiento,
                           PROCEDIMIENTOS=PROCEDIMIENTOS_DEMANDA, base=base, documento=nombre_documento(base, otro), plantilla=plantilla,
                           extras=extras, desconocidos=desconocidos, fecha_corte=_fecha_corte())


def _modelo_del_formulario(procedimiento):
    """Modelo predeterminado (None), uno guardado o un Word nuevo que se guarda en «Modelos de documentos»."""
    eleccion = request.form.get("modelo") or "predeterminado"
    if eleccion == "predeterminado":
        return None
    if eleccion == "nuevo":
        archivo = request.files.get("modelo_word")
        if not archivo or not archivo.filename.lower().endswith(".docx"):
            raise ValueError("Suba el modelo de demanda en Word (.docx).")
        carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_modelos")
        os.makedirs(carpeta, exist_ok=True)
        interno = f"{uuid.uuid4().hex}.docx"
        archivo.save(os.path.join(carpeta, interno))
        try:
            from docx import Document as Docx
            Docx(os.path.join(carpeta, interno))
        except Exception:
            os.remove(os.path.join(carpeta, interno))
            raise ValueError("No se pudo abrir el modelo Word. Verifique que sea un .docx válido.")
        nombre = (request.form.get("modelo_nombre") or "").strip()[:150] or \
            f"Demanda {procedimiento} - {os.path.splitext(archivo.filename)[0]}"[:150]
        pl = Plantilla(nombre=nombre, tipo="demanda", cartera="todas", archivo=interno,
                       nombre_archivo=re.sub(r"[^\w\-. ]", "", archivo.filename)[:255] or "modelo.docx", contenido="")
        db.session.add(pl)
        db.session.flush()
        auditar("Modelo de demanda", f"Subió «{pl.nombre}»")
        return pl
    pl = db.session.get(Plantilla, int(eleccion)) if eleccion.isdigit() else None
    if not pl or pl.tipo != "demanda" or not pl.activo:
        raise ValueError("Elija un modelo de demanda válido.")
    return pl


@bp.route("/masivas/generar/<token>", methods=["POST"])
@login_required
def generar_lote(token):
    _exigir_rol()
    if not re.fullmatch(r"[\w\-]+", token):
        abort(404)
    ruta = os.path.join(_carpeta_lotes(), f"revision_{token}.json")
    if not os.path.exists(ruta):
        flash("La revisión del lote ya no está disponible. Vuelva a subir el Excel.", "warning")
        return redirect(url_for("demandas.inicio", _anchor="masivas"))
    with open(ruta, encoding="utf-8") as fh:
        rev = json.load(fh)
    if rev["usuario_id"] != current_user.id:
        abort(403)
    procedimiento, base, otro = rev["procedimiento"], rev["base"], rev.get("otro", "")
    plantilla = db.session.get(Plantilla, rev["plantilla_id"]) if rev["plantilla_id"] else None
    casos = [c for c in revisar_lote(rev["filas"], procedimiento, base, plantilla, otro) if c["color"] != "rojo"]
    if not casos:
        flash("No hay socios/clientes para generar: todos quedaron fuera.", "warning")
        return redirect(url_for("demandas.inicio", _anchor="masivas"))
    lote = LoteDemanda(usuario_id=current_user.id, procedimiento=procedimiento, base=base, documento_otro=otro or None,
                       plantilla_id=plantilla.id if plantilla else None, archivo_excel=(rev["archivo"] or "")[:255],
                       filas=len(rev["filas"]), fecha_corte=_fecha_corte())
    db.session.add(lote)
    db.session.flush()
    zip_mem = io.BytesIO()
    resumen = []
    pendientes_lote = 0
    with zipfile.ZipFile(zip_mem, "w", zipfile.ZIP_DEFLATED) as zf:
        for caso in casos:
            op = db.session.get(Operacion, caso["op_id"])
            form, _ = _formulario(op, caso["fila"], procedimiento, base, otro)
            if plantilla:
                datos = datos_word_propio(op, form, caso["fila"], procedimiento)
                pendientes = 0
                for c in campos_del_modelo(plantilla):
                    if c != "tabla_pagos" and not str(datos.get(c, "")).strip():
                        datos[c] = f"[COMPLETAR: {c.replace('_', ' ')}]"
                        pendientes += 1
                datos.setdefault("_pagos", [])
                doc = llenar_word(ruta_modelo(plantilla), datos)
                cuantia = a_decimal(form.get("cuantia")) if form.get("cuantia") else None
            else:
                d = datos_demanda(op, form, [])
                doc, pendientes = redactar(d)
                cuantia = d["cuantia"]
            carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], str(op.socio_id))
            os.makedirs(carpeta, exist_ok=True)
            interno = f"{uuid.uuid4().hex}.docx"
            ruta_doc = os.path.join(carpeta, interno)
            doc.save(ruta_doc)
            nombre = re.sub(r"[^\w\- ]", "", f"{op.socio.cedula} - {op.socio.nombre} - {procedimiento}").strip()[:150] + ".docx"
            zf.write(ruta_doc, nombre)
            documento = Documento(origen="generado", socio_id=op.socio_id, operacion_id=op.id, usuario_id=current_user.id,
                                  tipo="Demanda", descripcion=f"Demanda en procedimiento {procedimiento} (lote {lote.id})",
                                  nombre_original=nombre, archivo=interno, tamano=os.path.getsize(ruta_doc))
            db.session.add(documento)
            db.session.flush()
            db.session.add(Demanda(operacion_id=op.id, socio_id=op.socio_id, usuario_id=current_user.id,
                                   procedimiento=procedimiento, garantia="ninguna", medida="ninguna", demandados=1,
                                   documento_base=base, documento_otro=otro or None,
                                   cuantia=cuantia, campos_pendientes=pendientes, documento_id=documento.id, lote_id=lote.id))
            registrar_gestion(op, current_user, categoria="judicial", tipo="Demanda generada", resultado="Por presentar",
                              observacion=(f"Demanda masiva (lote {lote.id}) en procedimiento {procedimiento}, con base en "
                                           f"{nombre_documento(base, otro).lower()}, sin medida "
                                           f"cautelar, un solo demandado. Cuantía: {dinero(cuantia)}."
                                           + (f" Quedan {pendientes} dato(s) por completar." if pendientes else "")),
                              origen="web")
            pendientes_lote += 1 if pendientes else 0
            resumen.append([op.socio.cedula, op.socio.nombre, op.numero, op.agencia or "", caso.get("estado", ""),
                            PROCEDIMIENTOS_DEMANDA[procedimiento].split(" (")[0], float(cuantia or 0), pendientes,
                            " ".join(caso["notas"]), nombre])
        wb = Workbook()
        ws = wb.active
        ws.title = "Lote"
        ws.append(["Cédula", "Nombre", "Operación", "Agencia", "Estado", "Procedimiento", "Cuantía",
                   "Datos por completar", "Observaciones", "Archivo"])
        for f in resumen:
            ws.append(f)
        xls = io.BytesIO()
        wb.save(xls)
        zf.writestr(f"resumen_lote_{lote.id}.xlsx", xls.getvalue())
    nombre_zip = f"lote_{lote.id}_{uuid.uuid4().hex[:8]}.zip"
    with open(os.path.join(_carpeta_lotes(), nombre_zip), "wb") as fh:
        fh.write(zip_mem.getvalue())
    lote.archivo_zip, lote.generadas = nombre_zip, len(casos)
    lote.excluidas, lote.con_pendientes = len(rev["filas"]) - len(casos), pendientes_lote
    auditar("Demandas masivas", f"Lote {lote.id}: {len(casos)} demandas en procedimiento {procedimiento}")
    db.session.commit()
    os.remove(ruta)
    flash(f"Lote {lote.id} generado: {len(casos)} demandas. Descargue el ZIP.", "success")
    return redirect(url_for("demandas.inicio", lote=lote.id, _anchor="masivas"))


@bp.route("/masivas/lote/<int:lote_id>/zip")
@login_required
def descargar_lote(lote_id):
    _exigir_rol()
    lote = db.get_or_404(LoteDemanda, lote_id)
    if lote.usuario_id != current_user.id and not current_user.ve_todo:
        abort(403)
    ruta = os.path.join(_carpeta_lotes(), lote.archivo_zip or "")
    if not lote.archivo_zip or not os.path.exists(ruta):
        flash("El ZIP de este lote ya no está en el servidor. Las demandas siguen en los documentos de cada socio.", "warning")
        return redirect(url_for("demandas.inicio", _anchor="masivas"))
    return send_file(ruta, as_attachment=True, download_name=f"demandas_lote_{lote.id}.zip")


@bp.route("/masivas/juicios/plantilla")
@login_required
def plantilla_juicios():
    _exigir_rol()
    filas = [[x.socio.cedula, x.socio.nombre, x.operacion.numero, "", "", x.procedimiento_nombre]
             for x in Demanda.query.order_by(Demanda.fecha.desc())
             if not x.operacion.numero_juicio and puede_ver_operacion(current_user, x.operacion)]
    return exportar.excel("numeros_de_juicio", "Juicios", ["Cédula", "Nombre", "Operación", "Número de juicio",
                                                           "Unidad judicial", "Procedimiento"], filas)


@bp.route("/masivas/juicios", methods=["POST"])
@login_required
def cargar_juicios():
    """Excel con cédula u operación y número de juicio: los asocia de una vez a las demandas presentadas."""
    _exigir_rol()
    from .models import tipo_proceso_de

    try:
        filas, _ = leer_casos(request.files.get("excel"))
    except (ValueError, AttributeError) as e:
        flash(str(e) if isinstance(e, ValueError) else "Suba el Excel con los números de juicio.", "danger")
        return redirect(url_for("demandas.inicio", _anchor="juicios"))
    hechos, errores = 0, []
    for n, fila in enumerate(filas, start=1):
        juicio = (fila.get("numero_juicio") or "").strip()
        if not juicio:
            continue
        ops, error = _buscar(fila, None)
        if error:
            errores.append(f"Fila {n}: {error}")
            continue
        if len(ops) > 1 and not fila.get("operacion"):
            demandadas = {x for (x,) in db.session.query(Demanda.operacion_id).filter(Demanda.operacion_id.in_([o.id for o in ops]))}
            ops = [o for o in ops if o.id in demandadas] or ops
            if len(ops) > 1:
                errores.append(f"Fila {n}: la cédula tiene varias operaciones; ponga el número de operación.")
                continue
        op = ops[0]
        datos = {"numero_juicio": juicio, "juzgado": fila.get("unidad_judicial") or ""}
        if fila.get("procedimiento"):
            datos["tipo_proceso"] = tipo_proceso_de(fila["procedimiento"])
        else:
            ultima = Demanda.query.filter_by(operacion_id=op.id).order_by(Demanda.fecha.desc()).first()
            if ultima:
                datos["tipo_proceso"] = ultima.procedimiento
        try:
            cambios = aplicar_datos_juicio(op, datos, current_user, origen="web")
        except ValueError as e:
            errores.append(f"Fila {n}: {e}")
            continue
        for x in Demanda.query.filter_by(operacion_id=op.id, estado="por_presentar"):
            x.estado = "presentada"
        if cambios:
            registrar_gestion(op, current_user, categoria="judicial", tipo="Demanda presentada",
                              resultado="Número de juicio asignado", observacion=f"Juicio N° {juicio}", origen="web")
            hechos += 1
    db.session.commit()
    auditar("Números de juicio por Excel", f"{hechos} asociados, {len(errores)} con observación")
    db.session.commit()
    flash(f"Números de juicio asociados: {hechos}." + (f" Con observaciones: {len(errores)}." if errores else ""),
          "success" if hechos else "info")
    for e in errores[:15]:
        flash(e, "warning")
    return redirect(url_for("demandas.inicio", _anchor="juicios"))
