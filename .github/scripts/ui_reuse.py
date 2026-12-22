"""Reuse an internal PR screen run only when all merge evidence agrees."""

import hashlib
import io
import json
import os
import platform
import re
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

REPO = "ninthsword/naver_weather"
WORKFLOW = ".github/workflows/ui-check.yml"
WORKFLOW_ID = 389488146
SCREEN = "Run Home Assistant and check its screens"
PRODUCE = "Record screen evidence"
LIMIT = 64 * 1024 * 1024
FILES = {
    "00-login.png",
    "01-home.png",
    "02-integrations.png",
    "03-search.png",
    "04-flow-user.png",
    "05-flow-device.png",
    "06-integration.png",
    "07-options.png",
    "08-device.png",
    "09-device-390.png",
    "10-entities.png",
    "11-entity-search.png",
    "12-card-picker.png",
    "13-card-editor.png",
    "card-a-drag-hourly-390.png",
    "card-a-drag-location-390.png",
    "card-a-first-1440.png",
    "card-a-first-390.png",
    "card-a-hourly-page-2-1440.png",
    "card-a-hourly-page-2-390.png",
    "card-a-second-1440.png",
    "card-a-second-390.png",
    "card-a-touch-390.png",
    "card-b-first-1440.png",
    "card-b-first-390.png",
    "card-b-second-1440.png",
    "card-b-second-390.png",
    "card-c-1440.png",
    "card-c-390.png",
    "current-location-normal-1440.png",
    "current-location-normal-390.png",
    "current-location-retained-1440.png",
    "current-location-retained-390.png",
    "home-assistant.log",
    "proof.json",
}


def require(condition):
    if not condition:
        raise ValueError("Incomplete screen evidence")


def number(value):
    require(type(value) is int and value > 0)
    return value


def run_child(*args):
    env = os.environ.copy()
    env.pop("GH_TOKEN", None)
    return subprocess.run(
        args, text=True, env=env, timeout=20, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ).stdout.strip()


def command(*args):
    output = run_child(*args)
    require(output)
    return output


def snapshot():
    env = os.environ
    require(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_RUN_ATTEMPT"] == "1")
    require(command("git", "rev-parse", "HEAD") == env["GITHUB_SHA"])
    headers = command("git", "cat-file", "commit", "HEAD").split("\n\n", 1)[0]
    parents = [line[7:] for line in headers.splitlines() if line.startswith("parent ")]
    require(len(parents) == 2)
    run_child(
        "git", "diff", "--quiet", parents[0], "HEAD", "--", WORKFLOW,
        ".github/scripts/ui_reuse.py", ".github/scripts/test_ui_reuse.py",
    )
    require(env["ImageOS"] and env["ImageVersion"])
    return {
        "tree": command("git", "rev-parse", "HEAD^{tree}"),
        "parents": parents,
        "image": env["ImageOS"],
        "version": env["ImageVersion"],
        "python": platform.python_version(),
        "ha": version("homeassistant"),
        "playwright": version("playwright"),
        "chromium": command(
            sys.executable, "-I", "-c",
            "from playwright.sync_api import sync_playwright\n"
            "with sync_playwright() as p:\n"
            "    browser = p.chromium.launch()\n"
            "    print(browser.version)\n"
            "    browser.close()",
        ),
        "node": command("node", "--version"),
    }


def proof(state, pr, run):
    return json.dumps({**state, "pr": number(pr), "run": number(run)}, sort_keys=True).encode()


def read_response(response, limit):
    require(response.status_code == 200 and "Link" not in response.headers)
    require(response.headers.get("Content-Encoding", "identity") == "identity")
    data = bytearray()
    for chunk in response.iter_raw(chunk_size=65536):
        require(len(data) + len(chunk) <= limit)
        data.extend(chunk)
    return bytes(data)


def download(path, *, public=False, archive=False):
    import httpx

    headers = {"User-Agent": "naver-weather-ui-check", "Accept-Encoding": "identity"}
    api_headers = headers.copy()
    if not public:
        api_headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    with httpx.stream(
        "GET", f"https://api.github.com/repos/{REPO}/{path}", headers=api_headers,
        timeout=8, follow_redirects=False, trust_env=False,
    ) as response:
        if not archive or response.status_code != 302:
            return read_response(response, LIMIT if archive else 2 * 1024 * 1024)
        require(not public and "Link" not in response.headers)
        target = urlsplit(response.headers["Location"])
        require(target.scheme == "https" and not target.fragment)
        require(re.fullmatch(
            r"productionresultssa[0-9]+\.blob\.core\.windows\.net|[a-z0-9-]+\.results\.githubusercontent\.com",
            target.netloc,
        ))
        require(target.path.startswith("/") and not target.path.startswith("//"))

    # A separate client keeps API cookies and authorization out of storage requests.
    with httpx.stream(
        "GET", target.geturl(), headers=headers, timeout=8, follow_redirects=False, trust_env=False,
    ) as storage:
        return read_response(storage, LIMIT)


def api(path, *, public=False):
    return json.loads(download(path, public=public))


def single(response, key):
    require(number(response["total_count"]) == 1)
    (item,) = response[key]
    return item


def verify_archive(data, digest, expected):
    require(digest == "sha256:" + hashlib.sha256(data).hexdigest())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        require(len(members) == len(FILES) and set(archive.namelist()) == FILES)
        require(sum(item.file_size for item in members) <= LIMIT)
        for item in members:
            require(item.orig_filename == item.filename and item.file_size > 0)
            require(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            require((item.external_attr >> 16) & 0o170000 in (0, 0o100000))
            if item.filename == "proof.json":
                require(item.file_size <= 4096 and archive.read(item) == expected)
            elif item.filename.endswith(".png"):
                require(archive.read(item).startswith(b"\x89PNG\r\n\x1a\n"))
            else:
                require(archive.read(item).strip())


def successful(record):
    return record["status"] == "completed" and record["conclusion"] == "success"


def lookup(state):
    env = os.environ
    require(env["GITHUB_EVENT_NAME"] == "push" and env["GITHUB_REF"] == "refs/heads/master")
    sha = env["GITHUB_SHA"]
    base, head = state["parents"]
    # The public endpoint requires no pull-requests permission.
    (pr,) = api(f"commits/{sha}/pulls", public=True)
    require(pr["merged_at"] and pr["state"] == "closed" and pr["merge_commit_sha"] == sha)
    require(pr["base"]["ref"] == "master" and pr["base"]["sha"] == base)
    require(pr["head"]["sha"] == head)
    require(pr["head"]["repo"]["full_name"] == pr["base"]["repo"]["full_name"] == REPO)
    push = api(f"actions/runs/{number(int(env['GITHUB_RUN_ID']))}")
    require(push["workflow_id"] == WORKFLOW_ID and push["head_sha"] == sha)
    run = single(api(
        f"actions/workflows/{WORKFLOW_ID}/runs?event=pull_request&head_sha={head}"
    ), "workflow_runs")
    run_id = number(run["id"])
    require(run["workflow_id"] == WORKFLOW_ID and run["path"] == WORKFLOW)
    require(run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO)
    require(run["head_sha"] == head and run["event"] == "pull_request")
    require(number(run["run_attempt"]) == 1 and successful(run))
    require(datetime.fromisoformat(run["updated_at"]) < datetime.fromisoformat(push["created_at"]))
    prefix = f"actions/runs/{run_id}"
    job = single(api(f"{prefix}/attempts/1/jobs"), "jobs")
    require(job["name"] == "Home Assistant 2026.10.0 screens" and successful(job))
    require(job["run_id"] == run_id and number(job["run_attempt"]) == 1)
    for name in (SCREEN, PRODUCE):
        (step,) = [s for s in job["steps"] if s["name"] == name]
        require(successful(step))
    artifact = single(api(f"{prefix}/artifacts"), "artifacts")
    require(artifact["name"] == f"ui-check-{run_id}-1")
    require(artifact["workflow_run"]["id"] == run_id and artifact["workflow_run"]["head_sha"] == head)
    require(artifact["expired"] is False and 0 < artifact["size_in_bytes"] <= LIMIT)
    require(datetime.fromisoformat(artifact["expires_at"]) > datetime.now(UTC))
    data = download(f"actions/artifacts/{number(artifact['id'])}/zip", archive=True)
    verify_archive(data, artifact["digest"], proof(state, pr["number"], run_id))
    return run_id


def main():
    state = snapshot()
    if sys.argv[1] == "record":
        require(os.environ["GITHUB_EVENT_NAME"] == "pull_request")
        data = proof(state, int(os.environ["PR_NUMBER"]), int(os.environ["GITHUB_RUN_ID"]))
        (Path(os.environ["RUNNER_TEMP"]) / "ui-check/proof.json").write_bytes(data)
    else:
        run_id = lookup(state)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(f"[병합 전 화면 검사 결과](https://github.com/{REPO}/actions/runs/{run_id})", file=summary)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("reuse=true", file=output)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("이전 화면 검사 결과를 확인할 수 없어 전체 검사를 유지합니다.")
        sys.exit(1)
