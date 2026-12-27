// Heartbeat ingestion mix: terminal signals plus a start -> success -> retry
// flow that exercises idempotent duplicate handling.
//
// Environment:
//   DATA_FILE   path to the seed JSON (required)
//   RATE        iterations per second (default 50)
//   DURATION    test duration (default 60s)
//   PRE_VUS     pre-allocated VUs (default 50)
//   MAX_VUS     maximum VUs (default 400)
//   SUMMARY_OUT optional path for a k6 summary JSON export
import http from "k6/http";
import { SharedArray } from "k6/data";
import { Counter } from "k6/metrics";

const urls = new SharedArray("urls", () => JSON.parse(open(__ENV.DATA_FILE)).heartbeat_urls);

const accepted = new Counter("heartbeat_accepted");
const duplicates = new Counter("heartbeat_duplicate");
const rateLimited = new Counter("heartbeat_rate_limited");
const unexpected = new Counter("heartbeat_unexpected");
const statusCounters = {};
for (const code of [200, 401, 409, 422, 429, 500, 503]) {
  statusCounters[code] = new Counter(`hb_status_${code}`);
}
const otherStatus = new Counter("hb_status_other");

export const options = {
  scenarios: {
    heartbeat: {
      executor: "constant-arrival-rate",
      rate: Number(__ENV.RATE || 50),
      timeUnit: "1s",
      duration: __ENV.DURATION || "60s",
      preAllocatedVUs: Number(__ENV.PRE_VUS || 50),
      maxVUs: Number(__ENV.MAX_VUS || 400),
    },
  },
  thresholds: {
    http_req_duration: ["p(95)<1000"],
  },
};

const jsonHeaders = { "Content-Type": "application/json" };

function baseUrl() {
  return urls[Math.floor(Math.random() * urls.length)];
}

function classify(response) {
  (statusCounters[response.status] || otherStatus).add(1);
  if (response.status === 200) {
    accepted.add(1);
  } else if (response.status === 429) {
    rateLimited.add(1);
  } else {
    unexpected.add(1);
  }
}

export default function () {
  const base = baseUrl();
  const roll = Math.random();

  if (roll < 0.5) {
    classify(
      http.post(`${base}/success`, null, { tags: { name: "hb-success" } }),
    );
  } else if (roll < 0.7) {
    classify(
      http.post(
        `${base}/fail`,
        JSON.stringify({ message: "load test failure" }),
        { headers: jsonHeaders, tags: { name: "hb-fail" } },
      ),
    );
  } else if (roll < 0.9) {
    const start = http.post(`${base}/start`, null, {
      tags: { name: "hb-start" },
    });
    if (start.status !== 200) {
      classify(start);
      return;
    }
    const executionId = start.json("execution_id");
    const body = JSON.stringify({ execution_id: executionId });
    classify(
      http.post(`${base}/success`, body, {
        headers: jsonHeaders,
        tags: { name: "hb-success-with-id" },
      }),
    );
    const retry = http.post(`${base}/success`, body, {
      headers: jsonHeaders,
      tags: { name: "hb-success-retry" },
    });
    if (retry.status === 200 && retry.json("result") === "duplicate") {
      duplicates.add(1);
    } else if (retry.status === 429) {
      rateLimited.add(1);
    } else {
      unexpected.add(1);
    }
  } else {
    const start = http.post(`${base}/start`, null, {
      tags: { name: "hb-start" },
    });
    if (start.status !== 200) {
      classify(start);
      return;
    }
    classify(
      http.post(
        `${base}/fail`,
        JSON.stringify({
          execution_id: start.json("execution_id"),
          message: "load test start/fail",
        }),
        { headers: jsonHeaders, tags: { name: "hb-fail-with-id" } },
      ),
    );
  }
}

export function handleSummary(summary) {
  const statusCounts = {};
  for (const [key, value] of Object.entries(summary.metrics)) {
    if (key.startsWith("hb_responses")) {
      statusCounts[key] = value.values.count;
    }
  }
  const files = {
    stdout: JSON.stringify(
      {
        http_reqs: summary.metrics.http_reqs.values,
        http_req_failed: summary.metrics.http_req_failed.values,
        http_req_duration: summary.metrics.http_req_duration.values,
        heartbeat_accepted: summary.metrics.heartbeat_accepted?.values,
        heartbeat_duplicate: summary.metrics.heartbeat_duplicate?.values,
        heartbeat_rate_limited: summary.metrics.heartbeat_rate_limited?.values,
        heartbeat_unexpected: summary.metrics.heartbeat_unexpected?.values,
        hb_responses: statusCounts,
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
