// Historial del socio: filtro por día, mes o periodo y por quién hizo la gestión, sin recargar la pantalla.
(() => {
  const caja = document.getElementById('hFiltro'); if (!caja) return;
  const ver = id => document.getElementById(id);
  const nGest = n => `${n} ${n === 1 ? 'gestión' : 'gestiones'}`;
  const totalInicial = ver('hTotal').textContent;
  const periodo = () => caja.querySelector('input[name=hPeriodo]:checked').value;

  function rango() {
    const p = periodo();
    if (p === 'dia') return [ver('hDia').value, ver('hDia').value];
    if (p === 'mes') return [`${ver('hMes').value}-01`, `${ver('hMes').value}-31`];  // se compara como texto
    if (p === 'rango') return [ver('hDesde').value, ver('hHasta').value];
    return ['', ''];
  }

  function aplicar() {
    const p = periodo(), quien = ver('hQuien').value, [desde, hasta] = rango();
    caja.querySelectorAll('[data-para]').forEach(e => {
      e.classList.toggle('d-none', e.dataset.para !== p);
      if (e.tagName === 'SPAN') e.classList.toggle('d-flex', e.dataset.para === p);
    });
    let total = 0, visibles = 0;
    document.querySelectorAll('.mes-historial').forEach(mes => {
      let nMes = 0, verMes = 0;
      mes.querySelectorAll('.dia-historial').forEach(dia => {
        const f = dia.dataset.dia, dentro = (!desde || f >= desde) && (!hasta || f <= hasta);
        let nDia = 0, verDia = 0;
        dia.querySelectorAll('li').forEach(li => {
          const si = dentro && (!quien || li.dataset.quien === quien);
          li.classList.toggle('d-none', !si);
          if (si) { verDia++; if (li.dataset.quien) nDia++; }
        });
        dia.classList.toggle('d-none', !verDia);
        dia.querySelector('.cuenta').textContent = nDia ? nGest(nDia) : '';
        nMes += nDia; verMes += verDia;
      });
      mes.classList.toggle('d-none', !verMes);
      mes.querySelector('.titulo-mes .cuenta').textContent = nGest(nMes);
      total += nMes; visibles += verMes;
    });
    ver('hNada').classList.toggle('d-none', visibles > 0);
    ver('hTotal').textContent = p === 'todo' && !quien ? totalInicial : nGest(total);
    // El archivo sale con el mismo filtro que la pantalla
    const q = new URLSearchParams();
    if (p === 'mes') { q.set('periodo', 'mes'); q.set('mes', ver('hMes').value); }
    else { if (desde) q.set('desde', desde); if (hasta) q.set('hasta', hasta); }
    if (quien) q.set('quien', quien);
    ['hExcel', 'hPdf'].forEach(id => { ver(id).href = ver(id).dataset.base + (q.toString() ? '&' + q : ''); });
  }
  caja.addEventListener('change', aplicar);
  aplicar();  // el navegador puede recordar el filtro al volver atrás
})();

// Informe SEPS: solo se piden (y se envían) las fechas de la opción marcada
(() => {
  const f = document.getElementById('formInformeSeps'); if (!f) return;
  const ajustar = () => {
    const p = f.querySelector('input[name=periodo]:checked').value;
    f.querySelectorAll('[data-para]').forEach(e => { e.disabled = e.dataset.para !== p; });
  };
  f.addEventListener('change', ajustar);
  f.addEventListener('submit', () => setTimeout(() => bootstrap.Modal.getInstance(document.getElementById('modalInformeSeps'))?.hide(), 300));
  ajustar();
})();
