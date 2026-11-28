import http from 'k6/http';
import exec from 'k6/execution';
import { sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';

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
const users = integer('UAS_LOGIN_VUS', 20000, 1, 20000);
const attempts = integer('UAS_LOGIN_ATTEMPTS', users, users, 20000);
const simultaneous = attempts === users;
const accountOffset = integer('UAS_LOGIN_ACCOUNT_OFFSET', 0, 0, 20000 - attempts);
const lead = integer('UAS_LOGIN_LEAD_SECONDS', 20, 1, 300);
const timeout = integer('UAS_LOGIN_TIMEOUT_SECONDS', 10, 1, 60);
const verifyEvery = integer('UAS_LOGIN_VERIFY_EVERY', 200, 1, 20000);
const verifyDelay = integer('UAS_LOGIN_VERIFY_DELAY_SECONDS', 5, 0, 120);
const oldUser = 'resepsionis';
const freshUser = 'kasir';
const countStarted = new Counter('burst_started');
const firstSecond = new Counter('burst_started_first_second');
const accepted = new Counter('burst_http_200');
const throttled = new Counter('burst_http_429');
const serverErrors = new Counter('burst_http_5xx');
const timeouts = new Counter('burst_timeouts');
const otherOutcomes = new Counter('burst_other');
const issued = new Counter('burst_issued_session_cookies');
const usable = new Rate('burst_sampled_cookie_valid');
const loginSuccess = new Rate('burst_success');
const sendOffset = new Trend('burst_send_offset_ms', true);
const loginDuration = new Trend('burst_http_duration_ms', true);
const probeSuccess = new Rate('burst_recovery_probe');
const recovered = new Trend('burst_recovery_ms', true);

export const options = {
  insecureSkipTLSVerify: __ENV.UAS_VERIFY_TLS !== '1',
  maxRedirects: 0,
  summaryTrendStats: ['min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max', 'count'],
  systemTags: ['status', 'method', 'name', 'scenario', 'error_code', 'expected_response'],
  thresholds: attempts === 1 ? { burst_success: ['rate==1'], burst_sampled_cookie_valid: ['rate==1'] } : {},
  scenarios: {
    burst: {
      executor: simultaneous ? 'per-vu-iterations' : 'shared-iterations',
      vus: users,
      iterations: simultaneous ? 1 : attempts,
      maxDuration: (lead + timeout + verifyDelay + (simultaneous ? 90 : 240)) + 's',
    },
    ...(simultaneous ? { recovery: {
      executor: 'per-vu-iterations',
      exec: 'recovery',
      vus: 1,
      iterations: 1,
      maxDuration: (lead + 250) + 's',
    } } : {}),
  },
};

function login(username, phase, jar) {
  const params = {
    headers: { 'Content-Type': 'application/json' },
    tags: { name: 'POST /api/auth/login', phase },
    timeout: timeout + 's',
    responseType: 'none',
  };
  if (jar) params.jar = jar;
  return http.post(origin + '/api/auth/login', JSON.stringify({ username, password }), params);
}

function cookie(response) {
  return response.cookies.simrs_session?.[0]?.value;
}

function sessionIsValid(token, expectedUsername, phase) {
  if (!token) return false;
  const response = http.get(origin + '/api/auth/me', {
    cookies: { simrs_session: { value: token, replace: true } },
    tags: { name: 'GET /api/auth/me', phase },
    timeout: timeout + 's',
  });
  if (response.status !== 200) return false;
  try {
    return response.json().username === expectedUsername;
  } catch (_) {
    return false;
  }
}

export function setup() {
  if (!password) throw new Error('Set AUTH_DEMO_PASSWORD or UAS_TEST_PASSWORD to a synthetic fixture credential');
  const response = login(oldUser, 'fixture', new http.CookieJar());
  if (response.status !== 200 || !cookie(response)) {
    throw new Error('Could not establish a pre-burst session; HTTP ' + response.status);
  }
  const startAt = integer('UAS_LOGIN_START_MS', Date.now() + lead * 1000, Date.now() + 500, Number.MAX_SAFE_INTEGER);
  return { startAt, token: cookie(response) };
}

function waitUntil(time) {
  const remaining = time - Date.now();
  if (remaining > 0) sleep(remaining / 1000);
}

export default function ({ startAt }) {
  const index = accountOffset + exec.scenario.iterationInTest;
  if (index >= 20000) throw new Error('Burst account index is outside the seeded fixture range');
  const username = 'burst' + String(index).padStart(5, '0');
  waitUntil(startAt);

  const offset = Date.now() - startAt;
  countStarted.add(1);
  firstSecond.add(offset >= 0 && offset < 1000 ? 1 : 0);
  sendOffset.add(offset);
  const response = login(username, 'burst');
  const token = cookie(response);
  loginDuration.add(response.timings.duration);
  loginSuccess.add(response.status === 200 && !!token);

  if (response.status === 200) accepted.add(1);
  else if (response.status === 429) throttled.add(1);
  else if (response.status >= 500 && response.status <= 599) serverErrors.add(1);
  else if (response.error_code === 1050 || response.error_code === 1211) timeouts.add(1);
  else otherOutcomes.add(1);

  if (response.status !== 200 || !token) return;
  issued.add(1);
  if ((index - accountOffset) % verifyEvery === 0) {
    sleep(verifyDelay + (index % 500) / 1000);
    usable.add(sessionIsValid(token, username, 'sample'));
  }
}

export function recovery({ startAt, token }) {
  const budget = 240000;
  waitUntil(startAt + 1000);
  let consecutive = 0;
  while (Date.now() - startAt < budget) {
    const oldOk = sessionIsValid(token, oldUser, 'recovery');
    const response = login(freshUser, 'recovery');
    const newOk = response.status === 200 && sessionIsValid(cookie(response), freshUser, 'recovery');
    const ok = oldOk && newOk;
    probeSuccess.add(ok);
    consecutive = ok ? consecutive + 1 : 0;
    if (consecutive === 3) {
      recovered.add(Date.now() - startAt);
      return;
    }
    sleep(5);
  }
}

export function handleSummary(data) {
  const values = (name) => data.metrics[name]?.values || {};
  const count = (name) => values(name).count || 0;
  const offsets = values('burst_send_offset_ms');
  const valid = values('burst_sampled_cookie_valid');
  const result = {
    target: attempts,
    configuredVUs: users,
    mode: simultaneous ? 'burst' : 'bounded-batch',
    started: count('burst_started'),
    startedInPlannedFirstSecond: count('burst_started_first_second'),
    earliestOffsetMs: offsets.min ?? null,
    latestOffsetMs: offsets.max ?? null,
    observedSendWindowMs: offsets.count ? offsets.max - offsets.min : null,
    http200: count('burst_http_200'),
    http429: count('burst_http_429'),
    http5xx: count('burst_http_5xx'),
    timeouts: count('burst_timeouts'),
    otherOutcomes: count('burst_other'),
    loginHttpP95Ms: values('burst_http_duration_ms')['p(95)'] ?? null,
    issuedCookies: count('burst_issued_session_cookies'),
    sampledCookies: (valid.passes || 0) + (valid.fails || 0),
    sampledValidCookies: valid.passes || 0,
    recoveryToThirdConsecutiveProbeMs: values('burst_recovery_ms').max ?? null,
  };
  const output = { stdout: JSON.stringify(result, null, 2) + '\n' };
  if (__ENV.UAS_SUMMARY) output[__ENV.UAS_SUMMARY] = JSON.stringify({ result, ...data }, null, 2);
  return output;
}
