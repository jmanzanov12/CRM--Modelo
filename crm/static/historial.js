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

  // Con «Todo», el mes en curso queda abierto y los anteriores plegados; en el celular se empieza por las últimas
  const celular = window.matchMedia('(max-width: 991px)').matches;
  const meses = [...document.querySelectorAll('.mes-historial')];
  meses.forEach(m => {
    if (celular && m.dataset.inicial === 'abierto' && m.querySelectorAll('li').length > +m.dataset.visibles) m.dataset.inicial = 'parcial';
  });

  function poner(mes, estado) {
    mes.dataset.estado = estado;
    mes.querySelector('.titulo-mes').setAttribute('aria-expanded', estado !== 'cerrado');
    if (estado === 'parcial') recortar(mes);
    const todos = meses.every(m => m.dataset.estado === 'abierto' || m.classList.contains('d-none'));
    ver('hTodo').querySelector('span').textContent = todos ? 'Contraer todo' : 'Desplegar todo';
  }

  // Deja a la vista solo las primeras gestiones del mes (según el filtro)
  function recortar(mes) {
    let quedan = +mes.dataset.visibles, ocultas = 0;
    mes.querySelectorAll('.dia-historial').forEach(dia => {
      let alguna = false;
      dia.querySelectorAll('li:not(.d-none)').forEach(li => {
        const fuera = quedan <= 0;
        li.classList.toggle('fuera', fuera);
        if (fuera) ocultas++; else { alguna = true; if (li.dataset.quien) quedan--; }
      });
      dia.classList.toggle('fuera', !alguna);
    });
    if (!ocultas) mes.dataset.estado = 'abierto';
  }

  // « · 21 de personas, 42 automáticas»
  function repartir(mes, dentroDe) {
    if (celular) return '';
    const n = {persona: 0, automatica: 0};
    mes.querySelectorAll('.dia-historial').forEach(d => {
      if (dentroDe(d.dataset.dia)) d.querySelectorAll('li').forEach(li => { if (li.dataset.quien) n[li.dataset.quien]++; });
    });
    return n.automatica ? ` · ${n.persona} de personas, ${n.automatica} automáticas` : '';
  }

  meses.forEach(m => {
    m.querySelector('.titulo-mes').addEventListener('click', () => poner(m, m.dataset.estado === 'cerrado' ? 'abierto' : 'cerrado'));
    m.querySelector('.ver-resto').addEventListener('click', () => poner(m, 'abierto'));
  });
  ver('hTodo').addEventListener('click', () => {
    const abrir = ver('hTodo').textContent.includes('Desplegar');
    meses.forEach(m => poner(m, abrir ? 'abierto' : 'cerrado'));
  });

  function aplicar() {
    const p = periodo(), quien = ver('hQuien').value, [desde, hasta] = rango();
    const dentroDe = f => (!desde || f >= desde) && (!hasta || f <= hasta);
    caja.querySelectorAll('[data-para]').forEach(e => {
      e.classList.toggle('d-none', e.dataset.para !== p);
      if (e.tagName === 'SPAN') e.classList.toggle('d-flex', e.dataset.para === p);
    });
    let total = 0, visibles = 0;
    document.querySelectorAll('.mes-historial').forEach(mes => {
      let nMes = 0, verMes = 0;
      mes.querySelectorAll('.dia-historial').forEach(dia => {
        const dentro = dentroDe(dia.dataset.dia);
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
      // El mes en curso sin movimientos se muestra solo cuando no hay filtro
      const vacio = !mes.querySelector('li') && p === 'todo' && !quien;
      mes.classList.toggle('d-none', !verMes && !vacio);
      mes.querySelector('.titulo-mes .cuenta').textContent = nGest(nMes) + (nMes && !quien ? repartir(mes, dentroDe) : '');
      total += nMes; visibles += verMes;
    });
    // Al elegir fechas se abre lo encontrado; con «Todo» se vuelve a la vista inicial
    meses.forEach(m => poner(m, p === 'todo' ? m.dataset.inicial : 'abierto'));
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
