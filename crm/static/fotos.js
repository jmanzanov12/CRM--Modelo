// Fotos y documentos desde el celular: tomar varias fotos seguidas con la cámara, elegir archivos,
// ver miniaturas, quitar alguna y reducir el tamaño antes de subir (ahorra datos móviles).
// Uso: <div data-fotos> con un <input type="file" data-destino name="..."> y botones [data-tomar] / [data-elegir].
(function () {
  const LADO = 2200, CALIDAD = 0.85;
  const soporta = (() => { try { new DataTransfer(); return true; } catch (e) { return false; } })();

  function reducir(archivo) {
    if (!/^image\/(jpeg|png|webp)$/.test(archivo.type) || archivo.size < 400 * 1024) return Promise.resolve(archivo);
    return new Promise(ok => {
      const img = new Image(), url = URL.createObjectURL(archivo);
      img.onload = () => {
        const f = Math.min(1, LADO / Math.max(img.width, img.height));
        const c = document.createElement('canvas');
        c.width = Math.round(img.width * f); c.height = Math.round(img.height * f);
        c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        c.toBlob(b => ok(b && b.size < archivo.size
          ? new File([b], archivo.name.replace(/\.\w+$/, '') + '.jpg', {type: 'image/jpeg', lastModified: Date.now()})
          : archivo), 'image/jpeg', CALIDAD);
      };
      img.onerror = () => { URL.revokeObjectURL(url); ok(archivo); };
      img.src = url;
    });
  }

  document.querySelectorAll('[data-fotos]').forEach(caja => {
    const destino = caja.querySelector('[data-destino]');
    if (!destino) return;
    if (!soporta) { destino.classList.remove('d-none'); caja.querySelectorAll('[data-tomar],[data-elegir]').forEach(b => b.classList.add('d-none')); return; }
    const miniaturas = caja.querySelector('.miniaturas') || caja.appendChild(Object.assign(document.createElement('div'), {className: 'miniaturas d-flex flex-wrap gap-2 mt-2'}));
    const lista = [];
    const crear = captura => {
      const i = document.createElement('input');
      i.type = 'file'; i.className = 'd-none';
      i.accept = captura ? 'image/*' : (destino.accept || '');
      if (captura) i.setAttribute('capture', 'environment'); else i.multiple = true;
      caja.appendChild(i);
      i.addEventListener('change', async () => {
        for (const a of i.files) lista.push(await reducir(a));
        i.value = ''; actualizar();
      });
      return i;
    };
    const camara = crear(true), selector = crear(false);
    caja.querySelector('[data-tomar]')?.addEventListener('click', () => camara.click());
    caja.querySelector('[data-elegir]')?.addEventListener('click', () => selector.click());

    function actualizar() {
      const dt = new DataTransfer();
      lista.forEach(a => dt.items.add(a));
      destino.files = dt.files;
      destino.dispatchEvent(new Event('change', {bubbles: true}));
      miniaturas.innerHTML = '';
      lista.forEach((a, n) => {
        const d = document.createElement('div');
        d.className = 'position-relative';
        const vista = a.type.startsWith('image/') ? `<img src="${URL.createObjectURL(a)}" alt="">`
          : `<div class="border rounded p-2 small bg-light" style="width:64px;height:64px;overflow:hidden"><i class="bi bi-file-earmark"></i> ${a.name.slice(0, 18)}</div>`;
        d.innerHTML = vista + '<button type="button" class="btn btn-sm btn-danger position-absolute top-0 end-0 py-0 px-1" title="Quitar">×</button>';
        d.querySelector('button').addEventListener('click', () => { lista.splice(n, 1); actualizar(); });
        miniaturas.appendChild(d);
      });
      const txt = caja.querySelector('[data-cuenta]');
      if (txt) txt.textContent = lista.length ? `${lista.length} archivo(s) listo(s)` : '';
      caja.querySelectorAll('[data-si-varias]').forEach(el => el.classList.toggle('d-none', lista.filter(a => a.type.startsWith('image/')).length < 2));
    }
  });

  // Botones [data-ubicacion="prefijo"]: llenan #prefijoLat y #prefijoLng con el GPS del celular
  document.querySelectorAll('[data-ubicacion]').forEach(btn => btn.addEventListener('click', () => tomarUbicacion(btn)));
  window.tomarUbicacion = function (btn) {
    const p = btn.dataset.ubicacion, txt = document.getElementById(p + 'Txt');
    if (!navigator.geolocation) { if (txt) txt.textContent = 'Este dispositivo no permite tomar la ubicación.'; return; }
    if (txt) { txt.className = 'small mt-1 text-muted'; txt.textContent = 'Obteniendo ubicación…'; }
    navigator.geolocation.getCurrentPosition(pos => {
      document.getElementById(p + 'Lat').value = pos.coords.latitude.toFixed(6);
      document.getElementById(p + 'Lng').value = pos.coords.longitude.toFixed(6);
      if (txt) { txt.className = 'small mt-1 text-success'; txt.textContent = `✓ Ubicación tomada (precisión ${Math.round(pos.coords.accuracy)} m)`; }
      btn.dispatchEvent(new CustomEvent('ubicacion', {bubbles: true}));
    }, () => { if (txt) { txt.className = 'small mt-1 text-danger'; txt.textContent = 'No se pudo obtener la ubicación: active el GPS y dé permiso al navegador.'; } },
    {enableHighAccuracy: true, timeout: 15000, maximumAge: 30000});
  };
})();
