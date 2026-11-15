import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';

const BASE_URL = (__ENV.BASE_URL || 'http://nginx-gateway:80').replace(/\/$/, '');
const servedBy = new Counter('served_by_requests');

export const options = {
  discardResponseBodies: true,
  scenarios: {
    hospital_traffic: {
      executor: 'ramping-vus',
      startVUs: 1,
      stages: [
        { duration: '15s', target: 50 },
        { duration: '20s', target: 200 },
        { duration: '30s', target: 500 },
        { duration: '10s', target: 0 },
      ],
      gracefulRampDown: '10s',
    },
  },
  thresholds: {
    http_req_duration: ['p(95)<500'],
    http_req_failed: ['rate<0.01'],
    checks: ['rate>0.99'],
    vus_max: ['value>=500'],
  },
};

function recordServedBy(response, service) {
  const hostname = response.headers['X-Served-By'] || response.headers['x-served-by'];
  if (hostname) {
    servedBy.add(1, { service, hostname });
  }
  return hostname;
}

function get(path, service) {
  const response = http.get(`${BASE_URL}${path}`, {
    tags: { service, method: 'GET' },
  });
  const hostname = recordServedBy(response, service);
  check(response, {
    [`${service} GET returns 200`]: (res) => res.status === 200,
    [`${service} exposes X-Served-By`]: () => Boolean(hostname),
  });
}

export default function () {
  const home = http.get(`${BASE_URL}/`, { tags: { service: 'frontend' } });
  check(home, { 'frontend GET returns 200': (res) => res.status === 200 });

  get('/api/pasien', 'pasien');
  get('/api/dokter', 'dokter');
  get('/api/jadwal', 'jadwal');
  get('/api/apotek/obat', 'apotek');
  get('/api/rawat-inap/kamar', 'rawat-inap');

  if (__ITER % 10 === 0) {
    const timePart = String(Math.floor(Date.now() / 1000) % 10000000).padStart(7, '0');
    const vuPart = String(__VU).padStart(3, '0');
    const iterationPart = String(__ITER).padStart(6, '0');
    const nik = `${timePart}${vuPart}${iterationPart}`;
    const response = http.post(
      `${BASE_URL}/api/pasien`,
      JSON.stringify({
        nik,
        nama: `Pasien Uji VU${__VU} Iter${__ITER}`,
        tgl_lahir: '1990-01-01',
        jaminan: 'Umum',
        alergi: '-',
      }),
      {
        headers: { 'Content-Type': 'application/json' },
        tags: { service: 'pasien', method: 'POST' },
      },
    );
    const hostname = recordServedBy(response, 'pasien');
    check(response, {
      'pasien POST returns 201': (res) => res.status === 201,
      'pasien POST exposes X-Served-By': () => Boolean(hostname),
    });
  }

  sleep(1);
}
