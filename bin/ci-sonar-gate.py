#!/usr/bin/env python3
"""Read the gate for this run's Sonar scanner task without following redirects."""

import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request

HOSTS = {"us": "https://sonarqube.us", "eu": "https://sonarcloud.io"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SonarAPIError(OSError):
    pass


def forbidden_reason(error):
    try:
        body = json.loads(error.read(4096))
    except (OSError, ValueError):
        return ""
    errors = body.get("errors") if isinstance(body, dict) else None
    if isinstance(errors, list) and any(
        isinstance(entry, dict)
        and entry.get("msg") == "Organization is not allowed to access data from non main branches."
        for entry in errors
    ):
        return ": organization does not allow access to non-main branch data"
    return ""


def fetch_json(opener, base, token, endpoint, **query):
    request = urllib.request.Request(
        f"{base}/api/{endpoint}?{urllib.parse.urlencode(query)}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with opener.open(request, timeout=15) as result:
            return json.load(result)
    except urllib.error.HTTPError as error:
        with error:
            reason = forbidden_reason(error) if error.code == 403 else ""
        raise SonarAPIError(f"{endpoint} returned HTTP {error.code}{reason}") from None


def gate_result(report, region, token, timeout=120):
    values = dict(line.split("=", 1) for line in report.splitlines() if "=" in line)
    task_id = values.get("ceTaskId", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise ValueError("scanner metadata is missing a valid ceTaskId")
    if region not in HOSTS:
        raise ValueError(f"unsupported Sonar region: {region!r}")

    base = HOSTS[region]
    opener = urllib.request.build_opener(NoRedirect())
    deadline = time.monotonic() + timeout
    while True:
        task = fetch_json(opener, base, token, "ce/task", id=task_id)["task"]
        if task["status"] == "SUCCESS":
            break
        if task["status"] not in {"PENDING", "IN_PROGRESS"}:
            raise ValueError(f"Sonar compute task ended with status {task['status']}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Sonar compute task did not finish in time")
        time.sleep(min(5, remaining))

    analysis_id = task["analysisId"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", analysis_id):
        raise ValueError("invalid Sonar analysis ID")
    gate = fetch_json(
        opener, base, token, "qualitygates/project_status", analysisId=analysis_id,
    )["projectStatus"]
    status = gate["status"]
    if status not in {"OK", "ERROR", "WARN", "NONE"}:
        raise ValueError(f"unexpected Sonar gate status: {status!r}")
    coverage = next(
        (c["actualValue"] for c in gate.get("conditions", []) if c["metricKey"] == "new_coverage"),
        "",
    )
    if coverage and not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?", coverage):
        raise ValueError("invalid new-code coverage in Sonar gate response")
    return status, coverage


def main():
    token = os.environ.get("SONAR_TOKEN")
    if not token:
        print("::warning::Sonar gate unavailable (gate reader token is not configured)")
        return 1
    try:
        path = Path(os.environ["RUNNER_TEMP"]) / (
            f"sonar-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}.txt"
        )
        status, coverage = gate_result(
            path.read_text(encoding="utf-8"), os.environ["CI_SONAR_REGION"], token,
        )
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
            print(f"status={status}\ncoverage={coverage}", file=out)
    except SonarAPIError as error:
        print(f"::warning::Sonar gate unavailable ({error})")
        return 1
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f"::warning::Sonar gate unavailable ({type(error).__name__})")
        return 1
    print(f"Sonar gate: {status}; new-code coverage: {coverage + '%' if coverage else 'not reported'}")
    return 0 if status == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
