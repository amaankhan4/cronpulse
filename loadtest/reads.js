// Authenticated read mix: dashboard summary, monitor list, execution history,
// and current-user lookup with one seeded session cookie.
//
// Environment:
//   DATA_FILE   path to the seed JSON (required)
//   RATE        iterations per second (default 20; 4 requests each)
//   DURATION    test duration (default 60s)
//   PRE_VUS     pre-allocated VUs (default 20)
//   MAX_VUS     maximum VUs (default 100)
//   SUMMARY_OUT optional path for a k6 summary JSON export
import http from "k6/http";
import { SharedArray } from "k6/data";

const seed = new SharedArray("seed", () => [JSON.parse(open(__ENV.DATA_FILE))]);
const data = seed[0];
const base = data.k6_base_url;
const readUser = data.read_user;
const monitorId = readUser.monitor_id;
const cookies = { cronpulse_session: readUser.session_cookie };

export const options = {
  scenarios: {
    reads: {
      executor: "constant-arrival-rate",
      rate: Number(__ENV.RATE || 20),
      timeUnit: "1s",
      duration: __ENV.DURATION || "60s",
      preAllocatedVUs: Number(__ENV.PRE_VUS || 20),
      maxVUs: Number(__ENV.MAX_VUS || 100),
    },
  },
  thresholds: {
    http_req_duration: ["p(95)<500"],
    http_req_failed: ["rate<0.01"],
  },
};

export default function () {
  http.get(`${base}/api/v1/dashboard/summary`, {
    cookies,
    tags: { name: "dashboard-summary" },
  });
  http.get(`${base}/api/v1/monitors?limit=20`, {
    cookies,
    tags: { name: "monitor-list" },
  });
  http.get(`${base}/api/v1/monitors/${monitorId}/executions?limit=20`, {
    cookies,
    tags: { name: "execution-history" },
  });
  http.get(`${base}/api/v1/auth/me`, {
    cookies,
    tags: { name: "auth-me" },
  });
}

export function handleSummary(summary) {
  const files = {
    stdout: JSON.stringify(
      {
        http_reqs: summary.metrics.http_reqs.values,
        http_req_failed: summary.metrics.http_req_failed.values,
        http_req_duration: summary.metrics.http_req_duration.values,
        vus_max: summary.metrics.vus_max?.values,
      },
      null,
      2,
    ),
  };
  if (__ENV.SUMMARY_OUT) {
    files[__ENV.SUMMARY_OUT] = JSON.stringify(summary, null, 2);
  }
  return files;
}
