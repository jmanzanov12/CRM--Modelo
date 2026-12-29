"""Demandas: generación de la demanda en Word para operaciones vencidas o castigadas.

Pedido de José (20-12-2026):
- El botón «Generar demanda» solo aparece si la operación está vencida o castigada.
- Se elige el DOCUMENTO QUE SUSTENTA la demanda (pagaré, letra de cambio, escritura pública, documento reconocido,
  pagaré prescrito, contrato de crédito, documentos del crédito u otro) y con él el sistema sugiere el procedimiento:
    · título ejecutivo (COGEP art. 347) dentro de los 5 años desde el vencimiento del plazo original → ejecutivo
      (Código Civil art. 2415; para pagaré y letra, Código de Comercio arts. 179 y 189);
    · pasados los 5 años (la acción ejecutiva se vuelve ordinaria, CC art. 2415) o pagaré prescrito → ordinario;
    · sin título ejecutivo: monitorio si la cuantía no supera 50 SBU (COGEP art. 356); si la supera, ordinario.
    · pasados 10 años desde el vencimiento se avisa que revise la prescripción (CC art. 2415).
- Luego la garantía (sin garantía, con garantes o con hipoteca) y la medida cautelar (embargo, prohibición
  de enajenar, secuestro o sin medida). Se elige una sola; los garantes se combinan con una medida.
- Si la carga no trae los garantes, se agregan aquí y quedan guardados en la operación.
- Los datos de la medida cautelar son opcionales: si quedan vacíos, la demanda deja el espacio resaltado
  en amarillo para que el abogado lo complete. Lo mismo con cualquier dato que falte.

El modelo de la demanda ejecutiva sigue la estructura de la demanda de referencia que dio José (numerales I a
XIII del art. 142 del COGEP). Los de monitorio y ordinario son provisionales hasta tener su formato.
"""
import os
import re
import uuid

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from . import exportar, normas, riesgo
from .auth import operaciones_visibles, puede_ver_operacion
from .documentos import fecha_letras, valor_en_letras
from .models import (GARANTIAS_DEMANDA, MEDIDAS_DEMANDA, PROCEDIMIENTOS_DEMANDA, Configuracion, Demanda, Documento,
                     GaranteOperacion, Operacion, Socio, db)
from .servicios import registrar_gestion
from .utils import a_decimal, a_entero, a_fecha, auditar, dinero, fecha_txt, hoy, limpiar_cedula, limpiar_texto

bp = Blueprint("demandas", __name__, url_prefix="/demandas")

ROLES_DEMANDA = ("admin", "lider", "abogado", "empresa")
ESTADOS_DEMANDABLES = ("vencida", "castigada")
ANIOS_EJECUTIVO = 5  # Código de Comercio, art. 179 (letra de cambio), aplicable al pagaré por el art. 189
SBU_POR_DEFECTO = 482  # salario básico unificado 2026; el administrador lo actualiza en Datos de la institución
SBU_MONITORIO = 50  # COGEP, art. 356


# --------------------------------------------------------------------------
# Reglas
# --------------------------------------------------------------------------
def puede_demandar(usuario):
    return usuario.rol in ROLES_DEMANDA


def estado_de(op):
    return riesgo.estado_de_operacion(op)


def es_demandable(op):
    return op.estado == "activa" and estado_de(op) in ESTADOS_DEMANDABLES


def tope_monitorio():
    norma = normas.valor("sbu", None)  # publicado por norma: vale para todos y no se cambia a mano
    if norma:
        return a_decimal(norma) * SBU_MONITORIO
    valor = a_decimal((Configuracion.valores().get("sbu_vigente") or "").replace("$", "").strip() or None)
    return (valor or SBU_POR_DEFECTO) * SBU_MONITORIO


def _sumar_anios(f, anios):
    try:
        return f.replace(year=f.year + anios)
    except ValueError:  # 29 de febrero
        return f.replace(year=f.year + anios, day=28)


def _tiempo(desde, hasta):
    meses = (hasta.year - desde.year) * 12 + hasta.month - desde.month - (1 if hasta.day < desde.day else 0)
    anios, meses = divmod(max(meses, 0), 12)
    partes = []
    if anios:
        partes.append(f"{anios} año{'s' if anios != 1 else ''}")
    if meses or not anios:
        partes.append(f"{meses} mes{'es' if meses != 1 else ''}")
    return " y ".join(partes)


# Documento que sustenta la demanda. «titulo»: es título ejecutivo (COGEP art. 347, numeral indicado).
DOCUMENTOS_BASE = {
    "pagare": {"nombre": "Pagaré a la orden", "titulo": True, "numeral": "5", "texto": "el Pagaré a la Orden"},
    "letra_cambio": {"nombre": "Letra de cambio", "titulo": True, "numeral": "4", "texto": "la Letra de Cambio"},
    "escritura": {"nombre": "Escritura pública (mutuo o reconocimiento de deuda)", "titulo": True, "numeral": "2",
                  "texto": "la escritura pública"},
    "documento_reconocido": {"nombre": "Documento privado reconocido (judicial o notarialmente)", "titulo": True,
                             "numeral": "3", "texto": "el documento privado legalmente reconocido"},
    "pagare_prescrito": {"nombre": "Pagaré prescrito (más de 5 años)", "titulo": False,
                         "texto": "el Pagaré a la Orden"},
    "contrato": {"nombre": "Contrato de crédito o mutuo", "titulo": False, "texto": "el contrato de crédito"},
    "documentos_credito": {"nombre": "Solicitud, estado de cuenta y tabla de amortización", "titulo": False,
                           "texto": "los documentos del crédito (solicitud, estado de cuenta y tabla de amortización)"},
    "otro": {"nombre": "Otro (indique cuál)", "titulo": False, "texto": ""},
}
CAMBIARIOS = ("pagare", "letra_cambio")  # prescripción del Código de Comercio, art. 179 (y 189 para el pagaré)


def documento_base(valor):
    """Clave del documento base. Acepta True/False de versiones anteriores (había pagaré / no había)."""
    if valor is True or valor in ("si", "sí"):
        return "pagare"
    if valor is False or valor == "no":
        return "contrato"
    return valor if valor in DOCUMENTOS_BASE else "pagare"


def nombre_documento(clave, otro=""):
    if clave == "otro":
        return (otro or "").strip() or "Otro documento"
    return DOCUMENTOS_BASE[documento_base(clave)]["nombre"]


def texto_documento(clave, otro=""):
    """Cómo se nombra el documento dentro de la demanda («el Pagaré a la Orden», «el contrato de crédito»…)."""
    clave = documento_base(clave)
    if clave == "otro":
        return f"el documento denominado «{otro.strip()}»" if (otro or "").strip() else "el documento que se adjunta"
    return DOCUMENTOS_BASE[clave]["texto"]


def sugerir_procedimiento(fecha_vencimiento, documento="pagare", cuantia=None, tope=None, fecha=None):
    """Devuelve (procedimiento, motivo) según el documento que sustenta la demanda. El abogado puede elegir otro."""
    fecha = fecha or hoy()
    tope = tope if tope is not None else tope_monitorio()
    clave = documento_base(documento)
    info = DOCUMENTOS_BASE[clave]
    nombre = info["nombre"].split(" (")[0].lower() if clave != "otro" else "el documento indicado"
    aviso = ""
    if fecha_vencimiento and fecha >= _sumar_anios(fecha_vencimiento, 2 * ANIOS_EJECUTIVO):
        aviso = (f" Atención: pasaron más de {2 * ANIOS_EJECUTIVO} años desde el vencimiento; revise la prescripción "
                 "de la acción ordinaria (Código Civil, art. 2415).")
    ley = "Código de Comercio, arts. 179 y 189; Código Civil, art. 2415" if clave in CAMBIARIOS else "Código Civil, art. 2415"
    if clave == "pagare_prescrito":
        return "ordinario", ("Pagaré prescrito: la acción ejecutiva se convierte en ordinaria (Código Civil, art. 2415)."
                             + aviso)
    if not info["titulo"]:
        if cuantia is not None and float(cuantia) <= float(tope):
            return "monitorio", (f"Con {nombre}, que no es título ejecutivo, y la cuantía ({dinero(cuantia)}) no supera "
                                 f"el tope del monitorio ({SBU_MONITORIO} SBU = {dinero(tope)}, COGEP art. 356)." + aviso)
        return "ordinario", (f"Con {nombre}, que no es título ejecutivo, y la cuantía ({dinero(cuantia)}) supera el tope "
                             f"del monitorio ({SBU_MONITORIO} SBU = {dinero(tope)})." + aviso)
    if not fecha_vencimiento:
        return "ejecutivo", (f"{info['nombre']} es título ejecutivo (COGEP art. 347). La carga no trae la fecha de "
                             f"vencimiento del plazo original: revise que no hayan pasado {ANIOS_EJECUTIVO} años ({ley}).")
    limite = _sumar_anios(fecha_vencimiento, ANIOS_EJECUTIVO)
    if fecha >= limite:
        return "ordinario", (f"El plazo original venció el {fecha_txt(fecha_vencimiento)}, hace "
                             f"{_tiempo(fecha_vencimiento, fecha)}: pasaron los {ANIOS_EJECUTIVO} años de la acción "
                             f"ejecutiva ({ley})." + aviso)
    if fecha_vencimiento > fecha:
        return "ejecutivo", (f"El plazo original vence el {fecha_txt(fecha_vencimiento)} y la operación ya está "
                             f"declarada de plazo vencido: va por ejecutivo con {nombre}.")
    return "ejecutivo", (f"{info['nombre']} es título ejecutivo (COGEP art. 347). El plazo original venció el "
                         f"{fecha_txt(fecha_vencimiento)}, hace {_tiempo(fecha_vencimiento, fecha)}: está dentro de los "
                         f"{ANIOS_EJECUTIVO} años (hasta el {fecha_txt(limite)}).")


def garantes_de(op):
    """Garantes de la operación: el que trae la carga del core y los agregados a mano."""
    lista = []
    agregados = GaranteOperacion.query.filter_by(operacion_id=op.id, activo=True).order_by(GaranteOperacion.id).all()
    cedulas = {limpiar_cedula(g.cedula) for g in agregados if g.cedula}
    if op.garante and (not op.cedula_garante or limpiar_cedula(op.cedula_garante) not in cedulas):
        lista.append({"id": "core", "calidad": "garante", "nombre": op.garante, "cedula": op.cedula_garante or "",
                      "email": "", "direccion": "", "origen": "Carga del core"})
    for g in agregados:
        lista.append({"id": str(g.id), "calidad": g.calidad or "garante", "nombre": g.nombre, "cedula": g.cedula or "",
                      "email": g.email or "", "direccion": g.direccion or "",
                      "origen": f"Agregado por {g.usuario.nombre if g.usuario else '—'} el {fecha_txt(g.creado)}"})
    return lista


# --------------------------------------------------------------------------
# Word: un dato vacío sale resaltado en amarillo para que el abogado lo complete
# --------------------------------------------------------------------------
class _Redactor:
    def __init__(self):
        from docx import Document as Docx
        from docx.shared import Pt

        self.doc = Docx()
        estilo = self.doc.styles["Normal"]
        estilo.font.name, estilo.font.size = "Arial", Pt(11)
        self.pendientes = 0

    def p(self, *partes, negrita=False, centrado=False, sangria=False):
        """Partes: texto, o (valor, 'qué falta') para un dato. Un dato vacío se resalta en amarillo."""
        from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
        from docx.shared import Cm

        par = self.doc.add_paragraph()
        par.alignment = WD_ALIGN_PARAGRAPH.CENTER if centrado else WD_ALIGN_PARAGRAPH.JUSTIFY
        if sangria:
            par.paragraph_format.left_indent = Cm(1)
        for parte in partes:
            if isinstance(parte, tuple):
                valor, falta = parte
                texto = str(valor).strip() if valor is not None else ""
                if texto:
                    r = par.add_run(texto)
                    r.bold = negrita
                else:
                    r = par.add_run(f"[COMPLETAR: {falta}]")
                    r.bold = True
                    r.font.highlight_color = WD_COLOR_INDEX.YELLOW
                    self.pendientes += 1
            else:
                r = par.add_run(parte)
                r.bold = negrita
        return par

    def titulo(self, texto):
        return self.p(texto, negrita=True, centrado=True)

    def aviso(self, texto):
        from docx.enum.text import WD_COLOR_INDEX

        par = self.doc.add_paragraph()
        r = par.add_run(texto)
        r.italic, r.font.highlight_color = True, WD_COLOR_INDEX.YELLOW
        return par


def _dato(valor, falta):
    return (valor, falta)


def _letras(valor):
    return valor_en_letras(valor) if valor not in (None, "") else ""


def _monto(valor):
    """2382.33 -> '$2.382,33' (como en las demandas)."""
    return "$" + f"{float(valor):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _usd(valor):
    return f"USD {_monto(valor)} ({_letras(valor)})" if valor not in (None, "") else ""


def redactar(d):
    """Arma el Word de la demanda con los datos `d` (ver datos_demanda). Devuelve (doc, campos_pendientes)."""
    w = _Redactor()
    proc = d["procedimiento"]
    if proc != "ejecutivo":
        w.aviso(f"Modelo provisional de demanda en procedimiento {proc}: revise los hechos, los fundamentos de derecho "
                "y la prueba antes de presentarla.")
    demandados = d["demandados"]
    nombres = [x["nombre"] for x in demandados]
    nombres_dem = nombres[0] if len(nombres) == 1 else ", ".join(nombres[:-1]) + " y " + nombres[-1]
    varios = len(demandados) > 1
    w.p("SEÑOR JUEZ O JUEZA DE LA ", _dato(d["unidad_judicial"].upper(), "unidad judicial competente"), ".", negrita=True)
    w.p("El juzgador ante quien comparezco queda determinado.")
    comparecientes = _comparecientes(d)
    plural = len(d["procuradores"]) > 1
    w.p(*comparecientes, ", ante usted, muy respetuosamente " + ("comparecemos y presentamos" if plural else "comparezco y presento")
        + " la siguiente demanda.")

    w.titulo("-I-")
    w.p("1. La designación de la o del juzgador ante quien se la propone.", negrita=True)
    w.p("En razón a la competencia, la presente demanda la propongo ante el Señor Juez o Jueza de la ",
        _dato(d["unidad_judicial"], "unidad judicial competente"), ".")

    w.titulo("-II-")
    w.p("2. Los nombres y apellidos completos, número de cédula de identidad o ciudadanía, pasaporte, estado civil, "
        "edad, profesión u ocupación, dirección domiciliaria y electrónica de la o del actor, casillero judicial o "
        "electrónico de su defensora o defensor público o privado. Cuando se actúa en calidad de procuradora o "
        "procurador o representante legal se hará constar también los datos de la o del representado.", negrita=True)
    w.p(*comparecientes, ".")

    w.titulo("-III-")
    w.p("3. El número del Registro Único de Contribuyentes en los casos que así se requiera.", negrita=True)
    w.p("Para el presente caso no se requiere RUC.")

    w.titulo("-IV-")
    w.p("4. Los nombres completos y la designación del lugar en que debe citarse a la o al demandado, además de "
        "dirección electrónica, si se conoce.", negrita=True)
    n = 1
    for x in demandados:
        etiqueta = "EL DEMANDADO" if x["calidad"] == "deudor" else ("EL CODEUDOR" if x["calidad"] == "codeudor" else "EL GARANTE")
        calidad = {"deudor": "deudor", "codeudor": "codeudor solidario"}.get(x["calidad"], "garante solidario")
        w.p(f"4.{n}.- {etiqueta}.- ", _dato(x["nombre"], "nombres completos"), ", con cédula de ciudadanía No. ",
            _dato(x["cedula"], "cédula"), f", en su calidad de {calidad}.")
        n += 1
    for x in demandados:
        if x.get("email") and d["citacion"] == "electronica":
            literal = d["literal_citacion"]
            fuente = (["citación, conforme consta en el literal ", _dato(literal, "literal del pagaré"),
                       " del pagaré a la orden adjunto a la demanda"] if d["es_pagare"]
                      else ["citación, conforme consta en ", d["documento_texto"], " que se adjunta a la demanda"])
            w.p(f"4.{n}.- LUGAR Y FORMA DE CITACIÓN.- A ", x["nombre"], " se le citará en su correo electrónico ",
                x["email"], ", dirección electrónica que, de manera libre, voluntaria y expresa, estipuló como lugar de ",
                *fuente, ", mediante boletas en el domicilio electrónico de "
                "conformidad con el Art. 55.1 del COGEP, en concordancia con los artículos 73 y 74 de la Ley Orgánica "
                "para la Transformación Digital y Audiovisual.")
        else:
            w.p(f"4.{n}.- LUGAR Y FORMA DE CITACIÓN.- A ", x["nombre"], " se le citará en su domicilio ubicado en ",
                _dato(x.get("direccion"), f"dirección de citación de {x['nombre']}"),
                ", de conformidad con los artículos 53 y siguientes del COGEP.")
        n += 1
    correos = [x["email"] for x in demandados if x.get("email")]
    if correos:
        w.p(f"4.{n}.- CORREOS DE {'LOS DEMANDADOS' if varios else 'EL DEMANDADO'}: Los correos electrónicos conocidos son: ",
            "; ".join(correos), ".")

    w.titulo("-V-")
    w.p("5. La narración de los hechos detallados y pormenorizados que sirven de fundamento a las pretensiones, "
        "debidamente clasificados y numerados.", negrita=True)
    socio = d["deudor"]
    w.p("5.1.- Es el caso Sr(a). Juez, que ", socio["nombre"], " solicitó y obtuvo un crédito en la ",
        _dato(d["institucion"], "nombre de la institución"), ", por la cantidad de ",
        _dato(_usd(d["monto"]), "monto concedido"), ", crédito signado con el número ", d["operacion"],
        ", tal y como consta en ", d["documento_texto"], " que adjunto a la demanda.")
    w.p("5.2.- Dicho valor fue desembolsado por parte de la Cooperativa el ", _dato(fecha_letras(d["fecha_desembolso"]), "fecha de desembolso"),
        ", en la cuenta de ahorros número ", _dato(d["cuenta"], "número de cuenta de ahorros"), ", a nombre de ", socio["nombre"], ".")
    w.p("5.3.- ", socio["nombre"], " se comprometió a cancelar dicha obligación en un plazo de ",
        _dato(d["plazo_cuotas"], "número de cuotas"), " cuotas mensuales, las cuales debían ser canceladas desde el ",
        _dato(fecha_letras(d["primera_cuota"]), "fecha de la primera cuota"), ", hasta el ",
        _dato(fecha_letras(d["ultima_cuota"]), "fecha de la última cuota"), ", a una tasa de interés efectiva del ",
        _dato(d["tasa"], "tasa de interés"), ".")
    w.p("5.4.- Su Señoría, de la tabla de amortización impresa a fecha actual, constatará que ", socio["nombre"],
        " ha cancelado ", _dato(d["cuotas_pagadas"], "cuotas pagadas"), " cuotas, quedando en mora a partir del dividendo ",
        _dato(d["dividendo_mora"], "número del primer dividendo impago"), ", esto es, desde el ",
        _dato(fecha_letras(d["fecha_mora"]), "fecha del primer dividendo impago"),
        ", quedando un saldo de capital vencido a la fecha de ", _dato(_usd(d["capital"]), "capital vencido"),
        ", tal como consta en el estado actual del crédito, mismo que se adjunta a la presente.")
    numeral = 5
    if d["es_pagare"]:
        w.p("5.5.- Por lo tanto y conforme lo establece el literal ", _dato(d["literal_vencimiento"], "literal del pagaré"),
            f" del pagaré a la orden, suscrito por {'los demandados' if varios else 'el demandado'}, la Cooperativa está "
            "facultada para dar por vencida la totalidad del plazo del préstamo y exigir el pago total de la obligación "
            "en caso de mora de una o más cuotas. En este sentido, conforme la tabla de amortización actual que se "
            "adjunta a la demanda, la obligación está declarada de plazo vencido, convirtiéndose en clara, determinada, "
            "líquida, pura y de plazo vencido, es decir, actualmente exigible.")
        numeral = 6
    else:
        w.p("5.5.- Conforme lo pactado en ", d["documento_texto"], ", en caso de mora de una o más cuotas la "
            "Cooperativa está facultada para dar por vencida la totalidad del plazo y exigir el pago total de la "
            "obligación, la misma que, conforme la tabla de amortización actual que se adjunta, está declarada de plazo "
            "vencido y es exigible en su totalidad.")
        numeral = 6
    if proc == "ordinario":
        if d["es_pagare"]:
            w.p(f"5.{numeral}.- El pagaré a la orden venció el ", _dato(fecha_letras(d["ultima_cuota"]), "fecha de vencimiento del pagaré"),
                ", por lo que la acción cambiaria derivada del título se encuentra prescrita, conforme el artículo 179 del "
                "Código de Comercio, aplicable al pagaré por el artículo 189 del mismo cuerpo legal, y el artículo 2415 "
                "del Código Civil, según el cual la acción ejecutiva se convierte en ordinaria. Sin embargo, la "
                "obligación de pago nacida del contrato de crédito subsiste y es exigible, razón por la cual se ejerce la "
                "acción ordinaria de cobro.")
        else:
            w.p(f"5.{numeral}.- La obligación consta en ", d["documento_texto"], ", en virtud del cual ",
                socio["nombre"], " se obligó a pagar el préstamo recibido en las condiciones pactadas, obligación que a la "
                "fecha se encuentra vencida e impaga.")
        numeral += 1
    elif proc == "monitorio":
        w.p(f"5.{numeral}.- La deuda es de dinero, líquida, exigible y de plazo vencido, y su monto no excede de cincuenta "
            "salarios básicos unificados; consta en ", d["documento_texto"], ", que no constituye título "
            "ejecutivo y se acompaña a la demanda.")
        numeral += 1
    garantes = [x for x in demandados if x["calidad"] != "deudor"]
    if garantes:
        w.p(f"5.{numeral}.- Para garantizar la obligación, ", ", ".join(x["nombre"] for x in garantes),
            f" {'suscribieron' if len(garantes) > 1 else 'suscribió'} "
            f"{d['documento_texto']} en calidad de "
            f"{'garantes solidarios' if len(garantes) > 1 else 'garante solidario'}, obligándose al pago en los mismos "
            "términos que el deudor principal.")
        numeral += 1
    if d["garantia"] == "hipoteca":
        w.p(f"5.{numeral}.- Para garantizar la obligación, se constituyó hipoteca sobre el inmueble ",
            _dato(d["hipoteca_bien"], "descripción, ubicación y linderos del inmueble hipotecado"),
            ", mediante escritura pública ", _dato(d["hipoteca_escritura"], "notaría, fecha de la escritura de hipoteca"),
            ", inscrita en el Registro de la Propiedad del cantón ", _dato(d["hipoteca_registro"], "cantón e inscripción"), ".")

    w.titulo("-VI-")
    w.p("6.- Los fundamentos de derecho que justifican el ejercicio de la acción, expuestos con claridad y precisión.", negrita=True)
    if proc == "ejecutivo":
        info = DOCUMENTOS_BASE[d["documento"]]
        art = f"Art. 347 numeral {info['numeral']}, y en los Arts. 348 y 349" if info.get("numeral") else "Arts. 347, 348 y 349"
        extra = {"pagare": "; así como lo establecido en los Arts. 186, 187, 188 y 189 del Código de Comercio",
                 "letra_cambio": "; así como lo establecido en el Código de Comercio respecto de la letra de cambio"}.get(d["documento"], "")
        w.p(f"FUNDAMENTOS DE DERECHO.- La presente demanda se fundamenta en lo dispuesto en el {art} del "
            "Código Orgánico General de Procesos, pues la obligación se encuentra contenida en título ejecutivo; es "
            "líquida, clara, pura, determinada y actualmente exigible, cumpliendo de esta manera con todos y cada uno de "
            f"los requisitos señalados en el COGEP{extra}.")
    elif proc == "monitorio":
        w.p("FUNDAMENTOS DE DERECHO.- La presente demanda se fundamenta en lo dispuesto en los Arts. 356, 357 y "
            "siguientes del Código Orgánico General de Procesos, pues se trata de una deuda de dinero, líquida, exigible "
            "y de plazo vencido, cuyo monto no excede de cincuenta salarios básicos unificados, que no consta en título "
            "ejecutivo y se prueba con los documentos que se acompañan.")
    else:
        w.p("FUNDAMENTOS DE DERECHO.- La presente demanda se fundamenta en lo dispuesto en los Arts. 289 y siguientes "
            "del Código Orgánico General de Procesos, y en los Arts. 1453, 1454, 1561, 2099 y 2415 del Código Civil, pues la "
            "obligación nació del contrato de crédito (mutuo) celebrado entre las partes, que es ley para los contratantes, se "
            "encuentra vencida e impaga, y la acción ordinaria no se encuentra prescrita.")

    w.titulo("-VII-")
    w.p("7.- El anuncio de los medios de prueba que se ofrece para acreditar los hechos.", negrita=True)
    w.p("7.1.- ANUNCIO DE MEDIOS DE PRUEBA.- Con la finalidad de probar los hechos que fundamentarán mi pretensión, en "
        "aplicación al Art. 159 y siguientes del Código Orgánico General de Procesos, anuncio como medio probatorio la "
        "siguiente prueba documental y testimonial, la misma que es útil, conducente y pertinente.")
    w.p("7.1.1.- Prueba Documental.", negrita=True)
    if d["es_pagare"] and proc == "ordinario":
        w.p("a) Pagaré a la Orden, por la cantidad de ", _dato(_usd(d["monto"]), "monto"), ", firmado por ", nombres_dem,
            ", junto con la solicitud y el contrato de crédito y el comprobante de desembolso; documentos con los cuales "
            "demuestro la existencia de la obligación.", sangria=True)
    elif d["es_pagare"]:
        w.p("a) Pagaré a la Orden, por la cantidad de ", _dato(_usd(d["monto"]), "monto"), ", debidamente firmado por ",
            nombres_dem, "; título con el cual demuestro la existencia de la obligación.", sangria=True)
    else:
        w.p("a) ", d["documento_nombre"], " de la operación número ", d["operacion"], ", que suscribieron ", nombres_dem,
            ", junto con el comprobante de desembolso; documentos con los cuales demuestro la existencia de la "
            "obligación.", sangria=True)
    w.p("b) Copia certificada del estado de cuenta del préstamo, en el cual se reflejan todos los pagos realizados; con "
        "el cual reconozco pagos parciales.", sangria=True)
    w.p("c) Copia certificada de la Tabla de Amortización impresa a fecha actual, en la que se evidencian las cuotas "
        "canceladas y las impagas; además, demuestro la declaratoria de plazo vencido.", sangria=True)
    if d["garantia"] == "hipoteca":
        w.p("d) Copia certificada de la escritura de hipoteca y certificado de gravámenes del inmueble hipotecado.", sangria=True)
    w.p("7.1.2.- Prueba Testimonial.", negrita=True)
    w.p("Conforme el Art. 187 del Código Orgánico General de Procesos, solicito se sirva receptar la declaración de parte de ",
        "; ".join(f"{x['nombre']}, con cédula de ciudadanía No. {x['cedula'] or '[COMPLETAR: cédula]'}" for x in demandados),
        f", {'quienes declararán' if varios else 'quien declarará'} sobre los hechos expuestos y sobre el objeto de la "
        "controversia. Prueba que es útil, conducente y pertinente.")

    w.titulo("-VIII-")
    w.p("8.- La solicitud de acceso judicial a la prueba debidamente fundamentada, si es del caso.", negrita=True)
    w.p("No se requiere acceso judicial a la prueba.")

    w.titulo("-IX-")
    w.p("9. La pretensión clara y precisa que se exige.", negrita=True)
    w.p("PRETENSIONES.- Con los antecedentes expuestos, " + ("concurrimos" if plural else "concurro")
        + " ante usted señor(a) Juez, en " + ("nuestra calidad de Procuradores Judiciales" if plural else "mi calidad de Procurador Judicial")
        + " del representante legal de la ", _dato(d["institucion"], "institución"), (", y demandamos a " if plural else ", y demando a "),
        nombres_dem, (", en forma solidaria," if varios else ""), " para que en sentencia se ordene el pago de:")
    w.p("a) El saldo del capital vencido a la fecha, que asciende a la suma de ", _dato(_usd(d["capital"]), "capital vencido"), ".", sangria=True)
    w.p("b) Los intereses vencidos y los que se vencieren hasta la solución o pago total de la obligación, calculados a "
        "partir del dividendo ", _dato(d["dividendo_mora"], "dividendo"), ", esto es desde el ",
        _dato(fecha_letras(d["fecha_mora"]), "fecha de mora"), ", hasta la cancelación total, los mismos que serán calculados pericialmente.", sangria=True)
    w.p("c) Los intereses de mora, calculados desde la misma fecha hasta la cancelación total de la obligación, los "
        "mismos que serán calculados pericialmente.", sangria=True)
    w.p("d) Las costas procesales, en las que se incluirán los gastos judiciales, extrajudiciales y honorarios "
        "profesionales de mi Abogado patrocinador.", sangria=True)
    w.p("RECONOCIMIENTO.- Ofrezco reconocer abonos parciales que se justifiquen conforme a derecho.")
    _medida(w, d)

    w.titulo("-X-")
    w.p("10. La cuantía del proceso cuando sea necesaria para determinar el procedimiento.", negrita=True)
    w.p("CUANTÍA.- De conformidad con lo establecido en el numeral 1 del Art. 144 del COGEP, me permito fijar la "
        "CUANTÍA en la cantidad de ", _dato(_usd(d["cuantia"]), "cuantía"), ", valor en el cual están incluidos los "
        "intereses líquidos del capital, los intereses pactados y los frutos que se han liquidado antes de proponer "
        "la demanda, conforme el estado actual del crédito (liquidación) que se adjunta.")

    w.titulo("-XI-")
    w.p("11. La especificación del procedimiento en que debe sustanciarse la causa.", negrita=True)
    texto_proc = {"ejecutivo": "el EJECUTIVO, de conformidad con los artículos 347, 348 y siguientes",
                  "monitorio": "el MONITORIO, de conformidad con los artículos 356, 357 y siguientes",
                  "ordinario": "el ORDINARIO, de conformidad con los artículos 289 y siguientes"}[proc]
    w.p(f"PROCEDIMIENTO.- El procedimiento es {texto_proc} del Código Orgánico General de Procesos COGEP.")

    w.titulo("-XII-")
    w.p("12. Las firmas de la o del actor o de su procuradora o procurador y de la o del defensor salvo los casos "
        "exceptuados por la ley.", negrita=True)
    w.p("Para notificaciones establezco los correos ", _dato(d["correos_notificacion"], "correos para notificaciones"), ".")
    w.p("Firmamos en la calidad en que comparecemos." if plural else "Firmo en la calidad en que comparezco.")
    for pr in d["procuradores"]:
        w.p("")
        w.p("")
        w.p(_dato(f"{pr['titulo']} {pr['nombre']}".strip(), "nombre del procurador"), centrado=True, negrita=True)
        w.p("Mat. ", _dato(pr["matricula"], "matrícula"), centrado=True)

    w.titulo("-XIII-")
    w.p("13. Los demás requisitos que las leyes de la materia determinen para cada caso.", negrita=True)
    anexos = []
    if d["es_pagare"]:
        anexos.append(("Original y copia del pagaré a la orden suscrito por ", nombres_dem, " por la cantidad de ",
                       _dato(_usd(d["monto"]), "monto"), "."))
    else:
        anexos.append(("Original o copia certificada de: ", d["documento_nombre"], ", y del comprobante de desembolso.",))
    anexos += [("Copia certificada del estado de cuenta del préstamo signado con el número ", d["operacion"], "."),
               ("Copia certificada del estado actual del préstamo, donde constan los rubros adeudados a la fecha (liquidación).",),
               ("Copia certificada de la Tabla de amortización a fecha actual.",)]
    if d["garantia"] == "hipoteca":
        anexos.append(("Copia certificada de la escritura de hipoteca y certificado de gravámenes del inmueble.",))
    anexos += [("Certificado de Registro Único de Contribuyentes de la ", _dato(d["institucion"], "institución"), "."),
               ("Ficha Informativa de Directivos y Representante Legal de Entidades del Sector Financiero Popular y Solidario.",),
               ("Copias simples de nuestras credenciales profesionales.",),
               ("Procuración Judicial, con la que legitimamos nuestra comparecencia.",)]
    for i, partes in enumerate(anexos, start=1):
        w.p(f"13.{i}.- ", *partes)
    return w.doc, w.pendientes


def _comparecientes(d):
    partes = []
    procs = d["procuradores"]
    for i, pr in enumerate(procs):
        if i:
            partes.append("; ")
        partes += [_dato(f"{pr['titulo']} {pr['nombre']}".strip().upper(), "nombre del procurador judicial"),
                   ", con cédula de ciudadanía número ", _dato(pr["cedula"], "cédula del procurador"), ", ",
                   _dato(pr["datos"], "edad, estado civil y domicilio del procurador"),
                   ", con matrícula profesional número ", _dato(pr["matricula"], "matrícula profesional")]
    calidad = "Procuradores Judiciales" if len(procs) > 1 else "Procurador Judicial"
    partes += [f", en {'nuestra' if len(procs) > 1 else 'mi'} calidad de {calidad} del ",
               _dato(f"{d['gerente_titulo']} {d['gerente_nombre']}".strip(), "nombre del gerente general"),
               ", con cédula de ciudadanía No. ", _dato(d["gerente_cedula"], "cédula del gerente"), ", ",
               _dato(d["gerente_datos"], "nacionalidad, estado civil, edad y profesión del gerente"),
               ", Gerente General y Representante Legal de la ", _dato(d["institucion"], "nombre de la institución"),
               ", con número de RUC ", _dato(d["institucion_ruc"], "RUC de la institución"),
               ", con domicilio principal en ", _dato(d["institucion_domicilio"], "domicilio de la institución"),
               ", de conformidad con la escritura de Procuración Judicial que en copia certificada se adjunta"]
    return partes


def _medida(w, d):
    if d["garantia"] == "hipoteca":
        w.p("MEDIDA SOBRE EL BIEN HIPOTECADO.- Al amparo de la garantía hipotecaria, solicito se ordene el embargo del "
            "inmueble hipotecado: ", _dato(d["hipoteca_bien"], "descripción del inmueble hipotecado"),
            ", inscrito en el Registro de la Propiedad del cantón ", _dato(d["hipoteca_registro"], "cantón e inscripción"),
            ", para lo cual se oficiará a dicho Registro.")
        return
    medida = d["medida"]
    if medida == "ninguna":
        return
    detalle = d["medida_detalle"]
    oficio = d["medida_oficio"]
    if medida == "embargo":
        w.p("MEDIDA CAUTELAR.- De conformidad con el Código Orgánico General de Procesos, solicito se ordene el EMBARGO "
            "de los siguientes bienes de propiedad de ", d["nombres_demandados"], ": ",
            _dato(detalle, "bienes, cuentas o valores a embargar"), ", para lo cual se oficiará a ",
            _dato(oficio, "entidad o registro al que se oficia"), ".")
    elif medida == "prohibicion":
        w.p("MEDIDA CAUTELAR.- De conformidad con el Código Orgánico General de Procesos, solicito se ordene la "
            "PROHIBICIÓN DE ENAJENAR del siguiente bien inmueble de propiedad de ", d["nombres_demandados"], ": ",
            _dato(detalle, "ubicación, linderos y datos de inscripción del inmueble"),
            ", para lo cual se oficiará al Registro de la Propiedad del cantón ",
            _dato(oficio, "cantón del Registro de la Propiedad"), ".")
    elif medida == "secuestro":
        w.p("MEDIDA CAUTELAR.- De conformidad con el Código Orgánico General de Procesos, solicito se ordene el "
            "SECUESTRO del siguiente bien mueble de propiedad de ", d["nombres_demandados"], ": ",
            _dato(detalle, "bien mueble o vehículo (marca, modelo, placa)"), ", para lo cual se oficiará a ",
            _dato(oficio, "entidad a la que se oficia (ANT, Policía…)"), ".")


# --------------------------------------------------------------------------
# Datos de la demanda: lo que hay en la base más lo que escribe el abogado en el formulario
# --------------------------------------------------------------------------
def _valor_conf(conf, clave):
    return (conf.get(clave) or "").strip()


def datos_demanda(op, form, garantes_elegidos):
    conf = Configuracion.valores()
    socio = op.socio
    procuradores = []
    for pref in ("procurador", "procurador2"):
        nombre = _valor_conf(conf, f"{pref}_nombre")
        if nombre or pref == "procurador":
            procuradores.append({k: _valor_conf(conf, f"{pref}_{k}") for k in ("titulo", "nombre", "cedula", "matricula", "datos", "email")})
    correos = _valor_conf(conf, "demanda_correos_notificacion") or "; ".join(
        x for x in [_valor_conf(conf, "institucion_correos_notificacion")] + [p["email"] for p in procuradores] if x)
    deudor = {"calidad": "deudor", "nombre": socio.nombre, "cedula": socio.cedula,
              "email": limpiar_texto(form.get("email_citacion")) or "", "direccion": limpiar_texto(form.get("direccion_citacion")) or ""}
    demandados = [deudor] + garantes_elegidos
    f = lambda k: limpiar_texto(form.get(k)) or ""  # noqa: E731
    documento = documento_base(form.get("documento") or form.get("tiene_pagare", "si"))
    otro = f("documento_otro")
    d = {
        "procedimiento": form.get("procedimiento"), "garantia": form.get("garantia") or "ninguna",
        "medida": form.get("medida") or "ninguna", "medida_detalle": f("medida_detalle"), "medida_oficio": f("medida_oficio"),
        "hipoteca_bien": f("hipoteca_bien"), "hipoteca_escritura": f("hipoteca_escritura"), "hipoteca_registro": f("hipoteca_registro"),
        "documento": documento, "documento_nombre": nombre_documento(documento, otro),
        "documento_texto": texto_documento(documento, otro), "es_pagare": documento in ("pagare", "pagare_prescrito"),
        "citacion": form.get("citacion") or "electronica",
        "unidad_judicial": f("unidad_judicial"), "operacion": op.numero,
        "monto": a_decimal(form.get("monto")), "capital": a_decimal(form.get("capital")), "cuantia": a_decimal(form.get("cuantia")),
        "fecha_desembolso": a_fecha(form.get("fecha_desembolso")), "cuenta": f("cuenta"), "plazo_cuotas": f("plazo_cuotas"),
        "primera_cuota": a_fecha(form.get("primera_cuota")), "ultima_cuota": a_fecha(form.get("ultima_cuota")),
        "tasa": f("tasa"), "cuotas_pagadas": f("cuotas_pagadas"), "dividendo_mora": f("dividendo_mora"),
        "fecha_mora": a_fecha(form.get("fecha_mora")),
        "literal_citacion": _valor_conf(conf, "demanda_literal_citacion") or "H",
        "literal_vencimiento": _valor_conf(conf, "demanda_literal_vencimiento") or "E",
        "institucion": _valor_conf(conf, "institucion") or current_app.config.get("NOMBRE_INSTITUCION", ""),
        "institucion_ruc": _valor_conf(conf, "institucion_ruc"), "institucion_domicilio": _valor_conf(conf, "institucion_domicilio"),
        "gerente_titulo": _valor_conf(conf, "gerente_titulo"), "gerente_nombre": _valor_conf(conf, "gerente_nombre"),
        "gerente_cedula": _valor_conf(conf, "gerente_cedula"), "gerente_datos": _valor_conf(conf, "gerente_datos"),
        "procuradores": procuradores, "correos_notificacion": correos,
        "deudor": deudor, "demandados": demandados, "nombres_demandados": ", ".join(x["nombre"] for x in demandados),
    }
    return d


def _valor_inicial(op):
    """Valores que se proponen en el formulario (el abogado los puede cambiar)."""
    from datetime import timedelta

    conf = Configuracion.valores()
    fecha_mora = hoy() - timedelta(days=op.dias_mora) if op.dias_mora else None
    return {
        "unidad_judicial": _valor_conf(conf, "demanda_unidad_judicial"),
        "email_citacion": op.socio.email or "", "direccion_citacion": op.socio.direccion or "",
        "monto": op.monto_original or "", "capital": op.saldo_capital or "", "cuantia": op.saldo_total or "",
        "fecha_desembolso": op.fecha_concesion, "ultima_cuota": op.fecha_vencimiento, "fecha_mora": fecha_mora,
        "fecha_vencimiento": op.fecha_vencimiento,
    }


# --------------------------------------------------------------------------
# Pantallas
# --------------------------------------------------------------------------
def _exigir_rol():
    if not puede_demandar(current_user):
        abort(403)


def _demandas_visibles():
    q = Demanda.query
    if not current_user.ve_todo:
        q = q.filter(Demanda.operacion_id.in_(operaciones_visibles(current_user).with_entities(Operacion.id)))
    return q


@bp.route("/")
@login_required
def inicio():
    """Pantalla «Demandas»: demanda por socio (buscando la cédula) y, más adelante, demandas masivas."""
    _exigir_rol()
    cedula = limpiar_cedula(request.args.get("cedula")) or ""
    texto = (request.args.get("cedula") or "").strip()
    resultados = []
    if texto:
        q = operaciones_visibles(current_user).join(Socio).filter(Operacion.estado == "activa")
        if cedula:
            q = q.filter(Socio.cedula.like(f"%{cedula}%"))
        else:
            q = q.filter(or_(Socio.nombre.ilike(f"%{texto}%"), Operacion.numero == texto))
        resultados = q.order_by(Socio.nombre, Operacion.numero).limit(100).all()
        if not resultados:
            flash("No se encontraron operaciones activas de su cartera con ese dato.", "info")
    base = operaciones_visibles(current_user).filter(Operacion.estado == "activa")
    candidatas = [o for o in base.filter(or_(Operacion.numero_juicio.is_(None), Operacion.numero_juicio == ""))
                  .filter(or_(Operacion.estado_cartera.in_(ESTADOS_DEMANDABLES), Operacion.dias_mora > 180)) if es_demandable(o)]
    demandas = _demandas_visibles().order_by(Demanda.fecha.desc()).limit(200).all()
    from .models import LoteDemanda, Plantilla

    lotes = LoteDemanda.query
    if not current_user.ve_todo:
        lotes = lotes.filter_by(usuario_id=current_user.id)
    return render_template("demandas/inicio.html", lotes=lotes.order_by(LoteDemanda.fecha.desc()).limit(50).all(),
                           modelos=Plantilla.query.filter_by(tipo="demanda", activo=True).order_by(Plantilla.nombre).all(),
                           lote_nuevo=a_entero(request.args.get("lote")), PROCEDIMIENTOS=PROCEDIMIENTOS_DEMANDA, DOCUMENTOS=DOCUMENTOS_BASE, texto=texto, resultados=resultados, es_demandable=es_demandable,
                           estado_de=estado_de, NOMBRES_ESTADO=riesgo.NOMBRES_ESTADO, demandas=demandas,
                           sin_juicio=len(candidatas), saldo_sin_juicio=sum(float(o.saldo_total or 0) for o in candidatas),
                           por_estado={e: sum(1 for o in candidatas if estado_de(o) == e) for e in ESTADOS_DEMANDABLES})


@bp.route("/exportar")
@login_required
def exportar_excel():
    _exigir_rol()
    filas = []
    for x in _demandas_visibles().order_by(Demanda.fecha.desc()):
        op = x.operacion
        filas.append([x.fecha, x.socio.nombre, x.socio.cedula, op.numero, op.agencia or "", riesgo.NOMBRES_ESTADO.get(estado_de(op), ""),
                      x.procedimiento_nombre, x.garantia_nombre, x.medida_nombre, x.demandados, x.cuantia,
                      op.saldo_capital, op.saldo_interes, op.saldo_mora, op.saldo_otros, op.saldo_total,
                      x.campos_pendientes, op.numero_juicio or "", "Presentada" if op.numero_juicio else "Por presentar",
                      x.usuario.nombre if x.usuario else ""])
    return exportar.excel("demandas_generadas", "Demandas", [
        "Fecha", "Socio", "Cédula", "Operación", "Agencia", "Estado de cartera", "Procedimiento", "Garantía",
        "Medida cautelar", "Demandados", "Cuantía", "Capital", "Interés", "Interés mora", "Otros", "Saldo total",
        "Datos por completar", "Número de juicio", "Situación", "Generada por"], filas)


@bp.route("/operacion/<int:op_id>", methods=["GET", "POST"])
@login_required
def generar(op_id):
    _exigir_rol()
    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        abort(403)
    if not es_demandable(op):
        flash(f"La operación {op.numero} está {riesgo.NOMBRES_ESTADO.get(estado_de(op), estado_de(op)).lower()}: "
              "la demanda solo se genera para operaciones vencidas o castigadas.", "warning")
        return redirect(url_for("main.ficha", socio_id=op.socio_id))
    from .reclamos import bloqueo_demanda

    if bloqueo_demanda(op):
        flash(f"No se genera la demanda: el socio {bloqueo_demanda(op)[0].lower()}{bloqueo_demanda(op)[1:]} "
              "Lea lo establecido en el aviso del reclamo.", "danger")
        return redirect(url_for("main.ficha", socio_id=op.socio_id))
    garantes = garantes_de(op)
    tope = tope_monitorio()
    if request.method == "POST":
        try:
            return _procesar(op, garantes, tope)
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "danger")
    inicial = _valor_inicial(op)
    sugerido, motivo = sugerir_procedimiento(op.fecha_vencimiento, True, op.saldo_total, tope)
    anteriores = Demanda.query.filter_by(operacion_id=op.id).order_by(Demanda.fecha.desc()).all()
    from .reclamos import reclamos_abiertos

    rec_abiertos = [r for r in reclamos_abiertos([op.socio_id]).get(op.socio_id, []) if r.afecta(op.id)]
    return render_template("demandas/generar.html", op=op, socio=op.socio, garantes=garantes, inicial=inicial,
                           reclamos_abiertos=rec_abiertos,
                           sugerido=sugerido, motivo=motivo, tope=tope, PROCEDIMIENTOS=PROCEDIMIENTOS_DEMANDA,
                           GARANTIAS=GARANTIAS_DEMANDA, MEDIDAS=MEDIDAS_DEMANDA, anteriores=anteriores, DOCUMENTOS=DOCUMENTOS_BASE,
                           estado=riesgo.NOMBRES_ESTADO.get(estado_de(op), ""), anios=ANIOS_EJECUTIVO,
                           form=request.form if request.method == "POST" else {})


def _garantes_del_formulario(op, garantes):
    """Garantes marcados y garantes nuevos escritos en el formulario (estos se guardan en la operación)."""
    elegidos = []
    marcados = set(request.form.getlist("garante_sel"))
    for g in garantes:
        if g["id"] in marcados:
            elegidos.append({"calidad": g["calidad"], "nombre": g["nombre"], "cedula": g["cedula"],
                             "email": limpiar_texto(request.form.get(f"garante_email_{g['id']}")) or g["email"],
                             "direccion": limpiar_texto(request.form.get(f"garante_dir_{g['id']}")) or g["direccion"]})
    nombres = request.form.getlist("nuevo_nombre")
    for i, nombre in enumerate(nombres):
        nombre = " ".join((nombre or "").split()).upper()
        if not nombre:
            continue
        valor = lambda campo: (request.form.getlist(campo)[i:i + 1] or [""])[0].strip()  # noqa: E731
        cedula = limpiar_cedula(valor("nuevo_cedula")) or valor("nuevo_cedula")
        if cedula and cedula == op.socio.cedula:
            raise ValueError("El garante no puede tener la misma cédula que el deudor.")
        calidad = valor("nuevo_calidad") if valor("nuevo_calidad") in ("garante", "codeudor") else "garante"
        g = GaranteOperacion(operacion_id=op.id, calidad=calidad, nombre=nombre[:200], cedula=cedula[:20] or None,
                             email=valor("nuevo_email")[:150] or None, direccion=valor("nuevo_direccion")[:300] or None,
                             usuario_id=current_user.id)
        db.session.add(g)
        auditar("Garante agregado", f"Operación {op.numero}: {nombre} {cedula}")
        elegidos.append({"calidad": calidad, "nombre": g.nombre, "cedula": g.cedula or "", "email": g.email or "",
                         "direccion": g.direccion or ""})
    return elegidos


def _procesar(op, garantes, tope):
    form = request.form
    procedimiento = form.get("procedimiento")
    if procedimiento not in PROCEDIMIENTOS_DEMANDA:
        raise ValueError("Elija el procedimiento.")
    garantia = form.get("garantia") or "ninguna"
    medida = form.get("medida") or "ninguna"
    if garantia not in GARANTIAS_DEMANDA or medida not in MEDIDAS_DEMANDA:
        raise ValueError("Elija la garantía y la medida cautelar.")
    if garantia == "hipoteca":
        medida = "ninguna"  # con hipoteca la medida es sobre el bien hipotecado: no se suma otra
    elegidos = _garantes_del_formulario(op, garantes) if garantia == "garantes" else []
    if garantia == "garantes" and not elegidos:
        raise ValueError("Marque al menos un garante o agregue sus datos.")
    documento = documento_base(form.get("documento"))
    if documento == "otro" and not (form.get("documento_otro") or "").strip():
        raise ValueError("Escriba cuál es el documento que sustenta la demanda.")
    sugerido, motivo = sugerir_procedimiento(a_fecha(form.get("fecha_vencimiento")) or op.fecha_vencimiento,
                                             documento, a_decimal(form.get("cuantia")), tope)
    d = datos_demanda(op, {**form.to_dict(), "garantia": garantia, "medida": medida}, elegidos)
    doc, pendientes = redactar(d)
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], str(op.socio_id))
    os.makedirs(carpeta, exist_ok=True)
    interno = f"{uuid.uuid4().hex}.docx"
    ruta = os.path.join(carpeta, interno)
    doc.save(ruta)
    nombre = re.sub(r"[^\w\- ]", "", f"Demanda {procedimiento} {op.socio.cedula} {op.socio.nombre}").strip()[:150] + ".docx"
    descripcion = (f"Demanda en procedimiento {procedimiento}; {GARANTIAS_DEMANDA[garantia].lower()}; "
                   f"{MEDIDAS_DEMANDA[medida].lower()}")
    documento = Documento(origen="generado", socio_id=op.socio_id, operacion_id=op.id, usuario_id=current_user.id,
                          tipo="Demanda", descripcion=descripcion[:300], nombre_original=nombre, archivo=interno,
                          tamano=os.path.getsize(ruta))
    db.session.add(documento)
    db.session.flush()
    demanda = Demanda(operacion_id=op.id, socio_id=op.socio_id, usuario_id=current_user.id, procedimiento=procedimiento,
                      procedimiento_sugerido=sugerido, motivo_sugerencia=motivo[:300], garantia=garantia, medida=medida,
                      documento_base=d["documento"], documento_otro=(d["documento_nombre"] if d["documento"] == "otro" else None),
                      medida_detalle="\n".join(x for x in (d["medida_detalle"], d["medida_oficio"], d["hipoteca_bien"],
                                                           d["hipoteca_escritura"], d["hipoteca_registro"]) if x) or None,
                      demandados=len(d["demandados"]), cuantia=d["cuantia"], campos_pendientes=pendientes,
                      documento_id=documento.id)
    db.session.add(demanda)
    obs = (f"{descripcion}. Demandados: {d['nombres_demandados']}. Cuantía: {dinero(d['cuantia'])}."
           + (f" Procedimiento sugerido por el sistema: {sugerido} ({motivo})" if sugerido != procedimiento else "")
           + (f" Quedan {pendientes} dato(s) resaltados en amarillo por completar." if pendientes else ""))
    registrar_gestion(op, current_user, categoria="judicial", tipo="Demanda generada", resultado="Por presentar",
                      observacion=obs[:4000], origen="web")
    auditar("Demanda generada", f"{op.socio.cedula} operación {op.numero}: {descripcion}")
    db.session.commit()
    flash(f"Demanda generada y guardada en los documentos del socio."
          + (f" Tiene {pendientes} dato(s) resaltados en amarillo para completar." if pendientes else ""), "success")
    return redirect(url_for("demandas.lista_socio", socio_id=op.socio_id, nueva=demanda.id))


@bp.route("/socio/<int:socio_id>")
@login_required
def lista_socio(socio_id):
    """Después de generar: descarga de la demanda y regreso a la ficha."""
    _exigir_rol()
    socio = db.get_or_404(Socio, socio_id)
    demandas = [x for x in Demanda.query.filter_by(socio_id=socio.id).order_by(Demanda.fecha.desc())
                if puede_ver_operacion(current_user, x.operacion)]
    if not demandas:
        abort(404)
    return render_template("demandas/socio.html", socio=socio, demandas=demandas, nueva=a_entero(request.args.get("nueva")))


@bp.route("/sugerencia")
@login_required
def sugerencia():
    """Sugerencia del procedimiento mientras el abogado cambia el formulario (pagaré, fecha, cuantía)."""
    _exigir_rol()
    try:
        fecha, cuantia = a_fecha(request.args.get("fecha")), a_decimal(request.args.get("cuantia"))
    except ValueError:
        return {"procedimiento": "", "motivo": "Revise la fecha o la cuantía."}
    proc, motivo = sugerir_procedimiento(fecha, request.args.get("documento") or request.args.get("pagare", "si"), cuantia)
    return {"procedimiento": proc, "motivo": motivo}


def demandables_de(operaciones):
    return [o for o in operaciones if es_demandable(o)]


from . import demandas_masivas  # noqa: E402,F401  (rutas de las demandas masivas en este mismo módulo «demandas»)
