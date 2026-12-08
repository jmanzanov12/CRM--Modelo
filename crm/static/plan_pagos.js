// Editor del plan de pagos (acuerdos y actas): cuotas de distinto valor, fechas libres y abonos extra.
(function () {
  function fmt(n) { return Number(n || 0).toLocaleString('es-EC', {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
  function iso(d) { return d.toISOString().slice(0, 10); }
  window.iniciarPlan = function (raiz) {
    const cuerpo = raiz.querySelector('.plan-filas');
    const total = raiz.querySelector('.plan-total');
    const plantilla = raiz.querySelector('template.plan-fila');
    function recalcular() {
      let t = 0, n = 0;
      cuerpo.querySelectorAll('tr').forEach(tr => { const v = parseFloat(tr.querySelector('[name=plan_valor]').value || 0); if (v > 0) { t += v; n++; } });
      if (total) total.textContent = `${n} pago(s) · total $ ${fmt(t)}`;
    }
    function agregar(fecha = '', valor = '', desc = 'Cuota') {
      const fila = plantilla.content.firstElementChild.cloneNode(true);
      fila.querySelector('[name=plan_fecha]').value = fecha;
      fila.querySelector('[name=plan_valor]').value = valor;
      fila.querySelector('[name=plan_desc]').value = desc;
      fila.querySelector('.plan-quitar').addEventListener('click', () => { fila.remove(); recalcular(); });
      fila.querySelectorAll('input,select').forEach(e => e.addEventListener('input', recalcular));
      cuerpo.appendChild(fila); recalcular();
    }
    raiz.querySelector('.plan-agregar')?.addEventListener('click', () => agregar('', '', 'Cuota'));
    raiz.querySelector('.plan-abono')?.addEventListener('click', () => agregar('', '', 'Abono extraordinario'));
    raiz.querySelector('.plan-limpiar')?.addEventListener('click', () => { cuerpo.innerHTML = ''; recalcular(); });
    raiz.querySelector('.plan-generar')?.addEventListener('click', () => {
      const valor = parseFloat(raiz.querySelector('.gen-valor').value || 0);
      const n = parseInt(raiz.querySelector('.gen-cuotas').value || 0);
      const dia = Math.min(Math.max(parseInt(raiz.querySelector('.gen-dia').value || 1), 1), 28);
      const inicio = raiz.querySelector('.gen-desde').value;
      if (!valor || !n || !inicio) { alert('Indique valor, número de cuotas, día de pago y desde qué mes.'); return; }
      let [y, m] = inicio.split('-').map(Number);
      for (let i = 0; i < n; i++) {
        const d = new Date(Date.UTC(y, m - 1 + i, dia));
        agregar(iso(d), valor.toFixed(2), 'Cuota');
      }
      ordenar();
    });
    function ordenar() {
      const filas = [...cuerpo.querySelectorAll('tr')];
      filas.sort((a, b) => (a.querySelector('[name=plan_fecha]').value || '9').localeCompare(b.querySelector('[name=plan_fecha]').value || '9'));
      filas.forEach(f => cuerpo.appendChild(f));
    }
    raiz.querySelector('.plan-ordenar')?.addEventListener('click', ordenar);
    // Tabla de pagos simulada en Excel: se lee en el servidor y se muestra aquí para revisarla antes de guardar.
    const archivo = raiz.querySelector('.plan-archivo');
    archivo?.addEventListener('change', async () => {
      const msg = raiz.querySelector('.plan-mensaje');
      if (!archivo.files.length) return;
      const datos = new FormData();
      datos.append('archivo', archivo.files[0]);
      datos.append('_csrf', archivo.dataset.csrf);
      msg.className = 'small plan-mensaje text-muted'; msg.textContent = 'Leyendo la tabla…';
      try {
        const r = await fetch(archivo.dataset.url, {method: 'POST', body: datos});
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || 'No se pudo leer el archivo.');
        cuerpo.innerHTML = '';
        j.plan.forEach(c => agregar(c[0], c[1].toFixed(2), c[2]));
        msg.className = 'small plan-mensaje text-success';
        msg.textContent = `Se cargaron ${j.plan.length} pagos. Revíselos abajo; puede cambiar cualquier fecha o valor.`;
      } catch (e) {
        msg.className = 'small plan-mensaje text-danger'; msg.textContent = e.message;
      }
      archivo.value = '';
    });
    (JSON.parse(raiz.dataset.inicial || '[]')).forEach(c => agregar(c[0], c[1], c[2]));
    recalcular();
  };
  document.querySelectorAll('.plan-pagos').forEach(window.iniciarPlan);
})();
