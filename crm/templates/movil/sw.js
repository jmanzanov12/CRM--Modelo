// Service worker del CRM (generado por el servidor).
const CACHE = '{{ version }}';
const ESTATICOS = {{ estaticos|tojson }};
const OFFLINE = '{{ offline }}';
const ESTATICO = '{{ prefijo_static }}';
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll([...ESTATICOS, OFFLINE])).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.startsWith(ESTATICO)) {  // archivos fijos: primero la copia guardada
    e.respondWith(caches.match(req).then(r => r || fetch(req).then(resp => {
      const copia = resp.clone(); caches.open(CACHE).then(c => c.put(req, copia)); return resp;
    })));
    return;
  }
  if (req.mode === 'navigate') {  // páginas: siempre del servidor; sin conexión, aviso
    e.respondWith(fetch(req).catch(() => caches.match(OFFLINE)));
  }
});
