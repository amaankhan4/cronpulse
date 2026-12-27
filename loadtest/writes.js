// Monitor write path: create then delete a monitor with a seeded session and
// CSRF token. Spread across several users because creation serializes on the
// owner's user row.
//
// Environment:
//   DATA_FILE   path to the seed JSON (required)
//   RATE        iterations per second (default 10; 2 requests each)
//   DURATION    test duration (default 60s)
//   PRE_VUS     pre-allocated VUs (default 10)
//   MAX_VUS     maximum VUs (default 50)
//   SUMMARY_OUT optional path for a k6 summary JSON export
import http from "k6/http";
import { SharedArray } from "k6/data";

const seed = new SharedArray("seed", () => [JSON.parse(open(__ENV.DATA_FILE))]);
const data = seed[0];
const base = data.k6_base_url;
const users = data.write_users;

export const options = {
  scenarios: {
    writes: {
      executor: "constant-arrival-rate",
      rate: Number(__ENV.RATE || 10),
      timeUnit: "1s",
      duration: __ENV.DURATION || "60s",
      preAllocatedVUs: Number(__ENV.PRE_VUS || 10),
      maxVUs: Number(__ENV.MAX_VUS || 50),
    },
  },
  thresholds: {
    http_req_duration: ["p(95)<1000"],
  },
};

function paramsFor(user, name) {
  return {
    cookies: {
      cronpulse_session: user.session_cookie,
      cronpulse_csrf: user.csrf_cookie,
    },
    headers: {
      "X-CSRF-Token": user.csrf_cookie,
      "Content-Type": "application/json",
    },
    tags: { name },
  };
}

export default function () {
  const user = users[Math.floor(Math.random() * users.length)];
  const created = http.post(
    `${base}/api/v1/monitors`,
    JSON.stringify({
      name: `k6-${__VU}-${__ITER}`,
      interval_seconds: 300,
      grace_seconds: 60,
    }),
    paramsFor(user, "monitor-create"),
  );
  if (created.status === 201) {
    http.del(
      `${base}/api/v1/monitors/${created.json("id")}`,
      null,
      paramsFor(user, "monitor-delete"),
    );
  }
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
