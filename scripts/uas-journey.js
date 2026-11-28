import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';

function integer(name, fallback, minimum, maximum) {
  const value = Number(__ENV[name] ?? fallback);
  if (!Number.isInteger(value) || value < minimum || value > maximum) {
    throw new Error(name + ' must be an integer from ' + minimum + ' to ' + maximum);
  }
  return value;
}

function privateOrigin(value) {
  const match = /^https:\/\/([a-z0-9.-]+)(?::(\d{1,5}))?\/?$/i.exec(value);
  const host = match && match[1].toLowerCase();
  if (!host || (match[2] && (+match[2] < 1 || +match[2] > 65535))) {
    throw new Error('BASE_URL must be a private HTTPS origin');
  }
  if (!['localhost', 'host.docker.internal', 'nginx-gateway'].includes(host)) {
    const octets = host.split('.');
    const ipv4 = octets.length === 4 && octets.every((part) => /^\d{1,3}$/.test(part) && +part <= 255);
    const privateHost = +octets[0] === 127 || +octets[0] === 10 ||
      (+octets[0] === 172 && +octets[1] >= 16 && +octets[1] <= 31) ||
      (+octets[0] === 192 && +octets[1] === 168);
    if (!ipv4 || !privateHost) throw new Error('BASE_URL must be a private HTTPS origin');
  }
  return value.replace(/\/$/, '');
}

const origin = privateOrigin(__ENV.BASE_URL || 'https://localhost:8443');
const password = __ENV.UAS_TEST_PASSWORD || __ENV.AUTH_DEMO_PASSWORD;
const smoke = __ENV.UAS_SMOKE === '1';
const reuseTestSessions = __ENV.UAS_REUSE_TEST_SESSIONS === '1';
const targets = smoke ? [1] : (__ENV.UAS_VU_TARGETS || '100,500,1000,2500,5000,10000').split(',').map(Number);
if (!targets.every((count, index) =>
  Number.isInteger(count) && count > (targets[index - 1] || 0) && count <= 10000)) {
  throw new Error('UAS_VU_TARGETS must contain ascending integers up to 10000');
}
const ramp = integer('UAS_RAMP_SECONDS', 120, 1, 3600);
const plateau = integer('UAS_PLATEAU_SECONDS', 300, 1, 3600);
const grace = integer('UAS_GRACE_SECONDS', 720, 1, 3600);
const waitMin = integer('UAS_WAIT_MIN_SECONDS', smoke ? 0 : 30, 0, 180);
const waitMax = integer('UAS_WAIT_MAX_SECONDS', smoke ? 0 : 60, waitMin, 180);
const seed = integer('UAS_SEED', 314159, 0, 1000000000);
const weeks = integer('UAS_BOOKING_WEEKS', 16, 1, 52);
const peak = targets[targets.length - 1];
const phases = targets.flatMap((target) => [
  { target, seconds: ramp, label: 'ramp_' + target },
  { target, seconds: plateau, label: 'plateau_' + target },
]);
const cutoff = phases.reduce((total, phase) => total + phase.seconds, 0) * 1000;
if (reuseTestSessions && !smoke && cutoff + grace * 1000 > 17 * 60000) {
  throw new Error('Diagnostic session reuse supports at most 17 minutes');
}
const services = ['pasien', 'dokter', 'jadwal', 'apotek', 'rawat-inap', 'billing'];
const roles = {
  resepsionis: 'resepsionis',
  dokter: 'dokter',
  apotek: 'apotek',
  rawat: 'rawat_inap',
  kasir: 'kasir',
};
const days = ['Minggu', 'Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu'];
const dayMs = 86400000;
const sessionCache = {};
const started = new Counter('journey_started');
const completed = new Counter('journey_completed');
const failures = new Counter('journey_failed');
const upstreamRequests = new Counter('journey_upstream_requests');
const duration = new Trend('journey_duration_ms', true);
const httpSuccess = http.expectedStatuses(200, 201);

function thresholdsForServices() {
  const thresholds = { checks: [smoke ? 'rate==1' : 'rate>0.99'] };
  if (smoke) thresholds.journey_completed = ['count==1'];
  for (const service of services) {
    thresholds['http_req_failed{service:' + service + ',phase:clinical}'] = ['rate<0.01'];
    thresholds['http_req_duration{service:' + service + ',operation:read,phase:clinical}'] = ['p(95)<500'];
    if (service !== 'dokter') {
      thresholds['http_req_duration{service:' + service + ',operation:write,phase:clinical}'] = ['p(95)<1500'];
    }
  }
  return thresholds;
}

export const options = {
  insecureSkipTLSVerify: __ENV.UAS_VERIFY_TLS !== '1',
  maxRedirects: 0,
  summaryTrendStats: ['min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max', 'count'],
  systemTags: ['status', 'method', 'name', 'scenario', 'check', 'error_code', 'expected_response'],
  thresholds: thresholdsForServices(),
  scenarios: {
    journey: smoke
      ? { executor: 'per-vu-iterations', vus: 1, iterations: 1, maxDuration: '3m' }
      : {
        executor: 'ramping-vus',
        startVUs: 0,
        stages: phases.map((phase) => ({ target: phase.target, duration: phase.seconds + 's' }))
          .concat({ target: 0, duration: '1s' }),
        gracefulRampDown: grace + 's',
        gracefulStop: (grace + 1) + 's',
      },
  },
};

function currentPhase() {
  if (smoke) return 'smoke';
  let age = (Date.now() - exec.scenario.startTime) / 1000;
  for (const phase of phases) {
    if (age < phase.seconds) return phase.label;
    age -= phase.seconds;
  }
  return 'drain';
}

function request(method, route, label, credentials, body, requestKey, phase) {
  const service = route.split('/')[2];
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (requestKey) {
    headers['Idempotency-Key'] = requestKey;
    headers['X-CSRF-Token'] = credentials.csrf;
  }
  const params = {
    headers,
    tags: {
      name: label,
      service,
      operation: method === 'GET' ? 'read' : 'write',
      phase,
      plateau: phase === 'fixture' ? 'fixture' : currentPhase(),
    },
    responseCallback: httpSuccess,
    timeout: '12s',
  };
  if (credentials) params.jar = credentials.jar;
  const response = http.request(method, origin + route, body === undefined ? null : JSON.stringify(body), params);
  const expected = method === 'POST' && ['register', 'booking', 'diagnosis', 'prescribe', 'admit', 'visit', 'invoice'].includes(label)
    ? 201 : 200;
  const servedBy = response.headers['X-Served-By'];
  if (servedBy && phase === 'clinical') upstreamRequests.add(1, { service, upstream: servedBy });
  if (!check(response, { [label + ': HTTP ' + expected]: (value) => value.status === expected })) {
    throw new Error(label + ' HTTP ' + response.status + (response.error_code ? ' (' + response.error_code + ')' : ''));
  }
  return response.json();
}

function login(role, phase) {
  const existing = sessionCache[role];
  if (existing && existing.expiresAt - 720000 > Date.now()) return existing;
  const credentials = { jar: new http.CookieJar() };
  const data = request('POST', '/api/auth/login', 'login', credentials, {
    username: role, password,
  }, null, phase);
  if (!data.csrf_token || !credentials.jar.cookiesForURL(origin).simrs_session?.[0]) {
    throw new Error('login issued no session cookie or CSRF token');
  }
  credentials.csrf = data.csrf_token;
  credentials.expiresAt = Date.now() + 1800000;
  sessionCache[role] = credentials;
  return credentials;
}

function selected(rows, name) {
  const ids = __ENV[name]?.split(',').map((id) => id.trim());
  if (!ids) return rows;
  const byId = new Map(rows.map((row) => [String(row.id), row]));
  return ids.map((id) => {
    if (!byId.has(id)) throw new Error(name + ' references an unavailable fixture ID');
    return byId.get(id);
  });
}

export function setup() {
  if (!password) throw new Error('Set AUTH_DEMO_PASSWORD or UAS_TEST_PASSWORD to a synthetic fixture credential');
  const runPrefix = __ENV.UAS_RUN_PREFIX || String(Date.now() % 10000000).padStart(7, '0');
  if (!/^\d{7}$/.test(runPrefix)) throw new Error('UAS_RUN_PREFIX must contain seven digits');
  const reference = new Date((__ENV.UAS_TEST_DATE || new Date().toISOString().slice(0, 10)) + 'T00:00:00Z');
  if (!Number.isFinite(+reference)) throw new Error('UAS_TEST_DATE must be YYYY-MM-DD');
  const reception = login(roles.resepsionis, 'fixture');
  const doctors = request('GET', '/api/dokter?status=On-Duty', 'fixture-doctors', reception, undefined, null, 'fixture');
  const doctorIds = new Set(doctors.map((doctor) => String(doctor.id)));
  const scheduleRows = request('GET', '/api/jadwal', 'fixture-schedules', reception, undefined, null, 'fixture');
  const schedules = selected(scheduleRows.filter((row) => doctorIds.has(String(row.dokter_id))), 'UAS_JADWAL_IDS');
  const drugRows = request('GET', '/api/apotek/obat', 'fixture-drugs', login(roles.apotek, 'fixture'), undefined, null, 'fixture');
  const drugs = selected(drugRows.filter((row) => row.stok > 0), 'UAS_OBAT_IDS').map((row) => String(row.id));
  const roomRows = request('GET', '/api/rawat-inap/kamar?status=Tersedia', 'fixture-rooms',
    login(roles.rawat, 'fixture'), undefined, null, 'fixture');
  const rooms = selected(roomRows, 'UAS_KAMAR_IDS').map((row) => String(row.id));
  if (!schedules.length || !drugs.length || rooms.length < Math.ceil(peak / 10)) {
    throw new Error('Fixture requires active schedules, stocked drugs, and at least ' + Math.ceil(peak / 10) + ' available rooms');
  }
  const shared = {};
  if (reuseTestSessions) {
    for (const role of Object.values(roles)) {
      const credentials = login(role, 'fixture');
      shared[role] = {
        token: credentials.jar.cookiesForURL(origin).simrs_session[0],
        csrf: credentials.csrf,
        expiresAt: credentials.expiresAt,
      };
    }
  }
  return { runPrefix, reference: +reference, schedules, drugs, rooms, shared };
}

function randomSource(vu, iteration) {
  let state = (seed + Math.imul(vu, 2654435761) + Math.imul(iteration, 1597334677)) >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

function visitDate(reference, day, week) {
  const weekday = days.indexOf(day);
  if (weekday < 0) throw new Error('Schedule fixture has an invalid weekday');
  const offset = (weekday - new Date(reference).getUTCDay() + 7) % 7;
  return new Date(reference + (offset + week * 7) * dayMs).toISOString().slice(0, 10);
}

function requireCheck(label, condition) {
  if (!check(condition, { [label]: (value) => value })) throw new Error(label);
}

function runJourney(fixtures, iteration, random) {
  const vu = exec.vu.idInTest;
  if (iteration >= 10000 || vu >= 100000) throw new Error('NIK fixture sequence exhausted');
  const key = fixtures.runPrefix + '-' + vu + '-' + iteration;
  const nik = fixtures.runPrefix + String(vu).padStart(5, '0') + String(iteration).padStart(4, '0');
  const choose = (items) => items[Math.floor(random() * items.length)];
  const wait = () => sleep(waitMin + random() * (waitMax - waitMin));
  const read = (route, label, role) => request('GET', route, label, login(role, 'auth-setup'), undefined, null, 'clinical');
  const mutate = (method, route, label, role, body) =>
    request(method, route, label, login(role, 'auth-setup'), body, key + '-' + label, 'clinical');

  const schedule = choose(fixtures.schedules);
  const tanggal = visitDate(fixtures.reference, schedule.hari, Math.floor(random() * weeks));
  const nama = 'Pasien sintetis ' + key;
  const patient = mutate('POST', '/api/pasien', 'register', roles.resepsionis, {
    nik, nama, tgl_lahir: '1990-01-01', jaminan: 'Umum', alergi: '-',
  });
  const pasien_id = String(patient.id);
  const patientDetail = read('/api/pasien/' + pasien_id, 'read-patient', roles.resepsionis);
  requireCheck('registration persisted', patientDetail.nik === nik);
  wait();

  const doctor = read('/api/dokter/' + schedule.dokter_id, 'read-doctor', roles.resepsionis);
  requireCheck('doctor on duty', doctor.status === 'On-Duty');
  const slot = read('/api/jadwal/' + schedule.id + '/sisa?tanggal=' + tanggal, 'slot-capacity', roles.resepsionis);
  requireCheck('appointment capacity available', slot.sisa > 0);
  const booking = mutate('POST', '/api/jadwal/booking', 'booking', roles.resepsionis, {
    jadwal_id: String(schedule.id), pasien_id, pasien_nama: nama, tanggal,
  });
  const encounter_id = String(booking.id);
  const bookingRoute = '/api/jadwal/booking/' + encounter_id + '/status';
  requireCheck('queue assigned', booking.status === 'Menunggu' && booking.no_antrean > 0);
  wait();

  mutate('PATCH', bookingRoute, 'start-exam', roles.resepsionis, { status: 'Diperiksa' });
  const diagnosis = mutate('POST', '/api/pasien/rekam-medis', 'diagnosis', roles.dokter, {
    pasien_id, encounter_id, tanggal, keluhan: 'Keluhan sintetis',
    diagnosis: 'Diagnosis simulasi', dokter: doctor.nama,
  });
  requireCheck('record linked to episode', String(diagnosis.encounter_id) === encounter_id);
  wait();

  let expectedDrugCost = 0;
  if (smoke || random() < 0.5) {
    const obat_id = choose(fixtures.drugs);
    const obat = read('/api/apotek/obat', 'read-drug-stock', roles.apotek);
    requireCheck('selected medicine stocked', obat.some((row) => String(row.id) === obat_id && row.stok > 0));
    const allergy = mutate('POST', '/api/apotek/validasi-alergi', 'allergy-check', roles.apotek, {
      alergi: '-', obat_ids: [obat_id],
    });
    requireCheck('allergy check accepted', allergy.aman === true);
    const prescription = mutate('POST', '/api/apotek/resep', 'prescribe', roles.dokter, {
      pasien_id, pasien_nama: nama, dokter_nama: doctor.nama, alergi_pasien: '-',
      encounter_id, tanggal, items: [{ obat_id, jumlah: 1, aturan_minum: 'Simulasi' }],
    });
    requireCheck('prescription linked to episode', String(prescription.encounter_id) === encounter_id);
    wait();
    const dispensed = mutate('POST', '/api/apotek/resep/' + prescription.id + '/serahkan', 'dispense', roles.apotek, {});
    requireCheck('prescription dispensed', dispensed.status === 'Diserahkan');
    expectedDrugCost = Number(dispensed.total);
  }

  let expectedStayCost = 0;
  // Each group of ten VUs has one inpatient lane and its own room.
  if (smoke || (vu - 1 + seed) % 10 === 0) {
    const kamar_id = fixtures.rooms[Math.floor((vu - 1) / 10)];
    const rooms = read('/api/rawat-inap/kamar?status=Tersedia', 'room-availability', roles.rawat);
    requireCheck('allocated room available', rooms.some((room) => String(room.id) === kamar_id));
    const admission = mutate('POST', '/api/rawat-inap/admisi', 'admit', roles.rawat, {
      kamar_id, pasien_id, pasien_nama: nama, dokter_nama: doctor.nama, encounter_id,
      diagnosis: 'Diagnosis simulasi',
    });
    requireCheck('admission linked to episode', String(admission.encounter_id) === encounter_id);
    wait();
    const admissionPath = '/api/rawat-inap/admisi/' + admission.id;
    mutate('POST', admissionPath + '/visite', 'visit', roles.dokter, {
      dokter: doctor.nama, catatan: 'Visite sintetis',
    });
    wait();
    const released = mutate('POST', admissionPath + '/checkout', 'checkout', roles.rawat, {
      catatan_pulang: 'Pasien sintetis selesai dirawat',
    });
    requireCheck('patient discharged', released.status === 'Pulang');
    expectedStayCost = Number(released.total_biaya);
    wait();
    mutate('PATCH', '/api/rawat-inap/kamar/' + kamar_id + '/status', 'room-cleaned', roles.rawat, {
      status: 'Tersedia',
    });
  }

  wait();
  const rekap = read('/api/billing/rekap?pasien_id=' + pasien_id + '&dokter_id=' + doctor.id +
    '&encounter_id=' + encounter_id, 'recap', roles.kasir);
  const expectedTotal = Number(doctor.tarif) + expectedDrugCost + expectedStayCost;
  requireCheck('recap complete and episode amount correct', rekap.peringatan?.length === 0 &&
    Number(rekap.total) === expectedTotal);
  const invoice = mutate('POST', '/api/billing/tagihan', 'invoice', roles.kasir, {
    pasien_id, pasien_nama: nama, encounter_id, dokter_id: String(doctor.id), jaminan: 'Umum',
    biaya_konsultasi: rekap.biaya_konsultasi, biaya_obat: rekap.biaya_obat, biaya_rawat: rekap.biaya_rawat,
  });
  requireCheck('invoice amount correct', Number(invoice.total) === expectedTotal);
  wait();
  const paid = mutate('POST', '/api/billing/tagihan/' + invoice.id + '/bayar', 'payment', roles.kasir, {
    metode: 'Tunai',
  });
  requireCheck('invoice paid', paid.status === 'Lunas');
  const final = mutate('PATCH', bookingRoute, 'finish-care', roles.resepsionis, { status: 'Selesai' });
  requireCheck('patient journey marked complete', final.status === 'Selesai');
}

export default function (fixtures) {
  if (!smoke && Date.now() >= exec.scenario.startTime + cutoff) {
    sleep(1);
    return;
  }
  const iteration = exec.vu.iterationInScenario;
  for (const [role, credentials] of Object.entries(fixtures.shared)) {
    if (!sessionCache[role]) {
      const jar = new http.CookieJar();
      jar.set(origin, 'simrs_session', credentials.token);
      sessionCache[role] = { jar, csrf: credentials.csrf, expiresAt: credentials.expiresAt };
    }
  }
  const start = Date.now();
  started.add(1);
  try {
    runJourney(fixtures, iteration, randomSource(exec.vu.idInTest, iteration));
    completed.add(1);
    duration.add(Date.now() - start);
  } catch (error) {
    failures.add(1);
    if (smoke || exec.vu.idInTest === 1) console.error(error.message);
  }
}

export function handleSummary(data) {
  const count = (name) => data.metrics[name]?.values.count || 0;
  const begun = count('journey_started');
  const finished = count('journey_completed');
  const completionRate = begun ? finished / begun : 0;
  const completionTarget = smoke ? 1 : 0.95;
  const result = {
    mode: smoke ? 'smoke' : 'journey',
    testSessionsReused: reuseTestSessions,
    targetPeak: peak,
    journeysStarted: begun,
    journeysCompleted: finished,
    journeysFailed: count('journey_failed'),
    completionRate,
    completionTarget,
    completionTargetMet: completionRate >= completionTarget,
  };
  const output = { stdout: JSON.stringify(result, null, 2) + '\n' };
  if (__ENV.UAS_SUMMARY) output[__ENV.UAS_SUMMARY] = JSON.stringify({ result, ...data }, null, 2);
  return output;
}
