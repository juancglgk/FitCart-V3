const CACHE_NAME = 'fitcart-v8';
const APP_SHELL = [
  './',
  './index.html',
  './manifest.json',
  './styles.css',
  './app.js',
  './recetas.json',
  './icon-192.png',
  './icon-512.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(APP_SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

// Solo cacheamos respuestas correctas (evita guardar un 404/500 como "versión offline")
async function guardar(request, response) {
  if (response && response.ok) {
    const cache = await caches.open(CACHE_NAME);
    await cache.put(request, response.clone());
  }
  return response;
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // ofertas.json: siempre red primero (datos frescos); caché solo como respaldo sin conexión.
  // Se guarda con una clave fija para ignorar el ?v=timestamp de la petición.
  if (url.pathname.endsWith('ofertas.json')) {
    event.respondWith(
      fetch(request, { cache: 'no-store' })
        .then((res) => guardar('./ofertas.json', res))
        .catch(() => caches.match('./ofertas.json'))
    );
    return;
  }

  // Resto de la app: caché primero y se refresca en segundo plano (carga instantánea y funciona offline)
  event.respondWith(
    caches.match(request).then((cached) => {
      const red = fetch(request).then((res) => guardar(request, res)).catch(() => cached);
      return cached || red;
    })
  );
});
