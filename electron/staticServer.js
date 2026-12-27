// Serves the EXISTING, already-built frontend/dist (produced by the
// unmodified `npm run build` in frontend/) over plain HTTP on localhost,
// so the absolute "/assets/..." paths that build already emits resolve
// correctly -- avoids touching frontend/vite.config.ts or the dev-server
// path documented in DEMO_START.md. Read-only static file server, no
// dependencies beyond Node's own http/fs.
const http = require('http');
const fs = require('fs');
const path = require('path');

const DIST_DIR = path.join(__dirname, '..', 'frontend', 'dist');
const STATIC_PORT = 5180;

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.woff2': 'font/woff2',
};

function startStaticServer(port) {
  return new Promise((resolve, reject) => {
    if (!fs.existsSync(path.join(DIST_DIR, 'index.html'))) {
      reject(new Error(`frontend/dist/index.html not found. Run "npm run build" in frontend/ first.`));
      return;
    }

    const server = http.createServer((req, res) => {
      let urlPath = decodeURIComponent((req.url || '/').split('?')[0]);
      if (urlPath === '/') urlPath = '/index.html';
      // Prevent path traversal outside DIST_DIR.
      const safePath = path.normalize(path.join(DIST_DIR, urlPath));
      if (!safePath.startsWith(DIST_DIR)) {
        res.writeHead(403).end('Forbidden');
        return;
      }
      fs.readFile(safePath, (err, data) => {
        if (err) {
          // SPA fallback: unknown paths serve index.html.
          fs.readFile(path.join(DIST_DIR, 'index.html'), (err2, indexData) => {
            if (err2) {
              res.writeHead(404).end('Not found');
              return;
            }
            res.writeHead(200, { 'Content-Type': CONTENT_TYPES['.html'] }).end(indexData);
          });
          return;
        }
        const ext = path.extname(safePath).toLowerCase();
        res.writeHead(200, { 'Content-Type': CONTENT_TYPES[ext] || 'application/octet-stream' }).end(data);
      });
    });

    server.on('error', reject);
    server.listen(port, '127.0.0.1', () => resolve(server));
  });
}

module.exports = { startStaticServer, DIST_DIR, STATIC_PORT };
