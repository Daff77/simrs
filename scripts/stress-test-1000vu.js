import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';

const BASE_URL = (__ENV.BASE_URL || 'http://nginx-gateway:80').replace(/\/$/, '');
const servedBy = new Counter('served_by_requests');

export const options = {
  discardResponseBodies: true,
  scenarios: {
    extreme_hospital_traffic: {
      executor: 'ramping-vus',
      startVUs: 0,
      startTime: '0s',
      stages: [
        { duration: '15s', target: 300 },
        { duration: '20s', target: 700 },
        { duration: '30s', target: 1000 },
        { duration: '20s', target: 1000 },
        { duration: '10s', target: 0 },
      ],
      gracefulRampDown: '5s',
    },
  },
  thresholds: {
    http_req_duration: ['p(95)<5000'],
    http_req_failed: ['rate<0.10'],
    checks: ['rate>0.90'],
    vus_max: ['value>=1000'],
  },
};

function recordServedBy(response, service) {
  const hostname = response.headers['X-Served-By'] || response.headers['x-served-by'];
  if (hostname) {
    servedBy.add(1, { service, hostname });
  }
  return hostname;
}

function request(path, service) {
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
  request('/api/pasien', 'pasien');
  request('/api/jadwal', 'jadwal');
  request('/api/apotek/resep', 'apotek');

  if (__ITER % 10 === 0) {
    const timePart = String(Date.now() % 10000000).padStart(7, '0');
    const vuPart = String(__VU).padStart(4, '0');
    const iterationPart = String(__ITER).padStart(5, '0');
    const nik = `${timePart}${vuPart}${iterationPart}`;
    const response = http.post(
      `${BASE_URL}/api/pasien`,
      JSON.stringify({
        nik,
        nama: `Stress Test VU${__VU} Iter${__ITER}`,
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
}
