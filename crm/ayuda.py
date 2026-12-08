"""Ayuda dentro de la aplicación: muestra las guías de docs/ como páginas."""
import os
import re
from html import escape

from flask import Blueprint, abort, render_template
from flask_login import current_user, login_required
from markupsafe import Markup

from config import BASE_DIR

bp = Blueprint("ayuda", __name__)
GUIAS = {
    "uso": ("Guía práctica de uso", "GUIA_DE_USO.md", None),
    "funcionamiento": ("Guía de funcionamiento (administrador)", "GUIA_DE_FUNCIONAMIENTO.md", ("admin", "lider")),
    "sistemas": ("Guía para el área de sistemas", "GUIA_SISTEMAS.md", ("admin",)),
}


def _en_linea(texto):
    t = escape(texto)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"`(.+?)`", r"<code>\1</code>", t)
    t = re.sub(r"(?<![\w*])\*(.+?)\*(?!\w)", r"<em>\1</em>", t)
    t = re.sub(r"\[(.+?)\]\((.+?)\)", r"\1", t)
    return t


def markdown_a_html(md):
    """Conversor sencillo (títulos, listas, tablas, código y párrafos) para las guías."""
    salida, lista, parrafo, i = [], None, [], 0
    lineas = md.splitlines()

    def cerrar():
        nonlocal lista, parrafo
        if parrafo:
            salida.append("<p>" + _en_linea(" ".join(parrafo)) + "</p>")
            parrafo = []
        if lista:
            salida.append(f"</{lista}>")
            lista = None

    while i < len(lineas):
        linea = lineas[i]
        s = linea.strip()
        if s.startswith("```"):
            cerrar()
            bloque = []
            i += 1
            while i < len(lineas) and not lineas[i].strip().startswith("```"):
                bloque.append(escape(lineas[i]))
                i += 1
            salida.append("<pre class='bg-light p-2 rounded small'>" + "\n".join(bloque) + "</pre>")
        elif s.startswith("|"):
            cerrar()
            filas = []
            while i < len(lineas) and lineas[i].strip().startswith("|"):
                celdas = [c.strip() for c in lineas[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-+:?", c) for c in celdas):
                    filas.append(celdas)
                i += 1
            i -= 1
            html = "<div class='table-responsive'><table class='table table-sm table-bordered small'>"
            for n, f in enumerate(filas):
                etiqueta = "th" if n == 0 else "td"
                html += "<tr>" + "".join(f"<{etiqueta}>{_en_linea(c)}</{etiqueta}>" for c in f) + "</tr>"
            salida.append(html + "</table></div>")
        elif m := re.match(r"(#{1,4}) (.*)", s):
            cerrar()
            nivel = min(len(m.group(1)) + 1, 5)
            salida.append(f"<h{nivel} class='mt-3'>{_en_linea(m.group(2))}</h{nivel}>")
        elif m := re.match(r"([-•]|\d+\.) (.*)", s):
            if parrafo:
                salida.append("<p>" + _en_linea(" ".join(parrafo)) + "</p>")
                parrafo = []
            tipo = "ol" if m.group(1)[0].isdigit() else "ul"
            if lista != tipo:
                if lista:
                    salida.append(f"</{lista}>")
                salida.append(f"<{tipo}>")
                lista = tipo
            salida.append("<li>" + _en_linea(m.group(2)) + "</li>")
        elif not s:
            cerrar()
        elif lista and linea.startswith(" "):
            salida[-1] = salida[-1][:-5] + " " + _en_linea(s) + "</li>"
        else:
            if lista:
                salida.append(f"</{lista}>")
                lista = None
            parrafo.append(s)
        i += 1
    cerrar()
    return Markup("\n".join(salida))


@bp.route("/ayuda")
@bp.route("/ayuda/<guia>")
@login_required
def ver(guia="uso"):
    if guia not in GUIAS:
        abort(404)
    titulo, archivo, roles = GUIAS[guia]
    if roles and current_user.rol not in roles:
        abort(403)
    ruta = os.path.join(BASE_DIR, "docs", archivo)
    contenido = open(ruta, encoding="utf-8").read() if os.path.exists(ruta) else "La guía no está disponible."
    disponibles = {k: v[0] for k, v in GUIAS.items() if not v[2] or current_user.rol in v[2]}
    return render_template("ayuda.html", html=markdown_a_html(contenido), titulo=titulo, guia=guia,
                           disponibles=disponibles)
