#!/usr/bin/env python3
"""Submit the requested Git commit to the SmaugBox COPR project and await its build."""

import argparse
import json
import os
import re
import time
import uuid
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


COPR = "https://copr.fedorainfracloud.org"
OWNER = "mheiss"
PROJECT = "smaugbox"
PACKAGE = "smaugbox19"
SOURCE = "https://github.com/mwheiss/smaugbox.git"


def api(path):
    with urlopen(f"{COPR}/api_3/{path}", timeout=30) as response:
        return json.load(response)


def latest_build():
    query = urlencode({
        "ownername": OWNER, "projectname": PROJECT,
        "packagename": PACKAGE, "with_latest_build": "true",
    })
    return api(f"package?{query}")["builds"]["latest"]


def build_commit(build):
    if build:
        return api(f"build/source-build-config/{build['id']}")["source_dict"].get("committish")
    return None


def submit(commit):
    hook = os.environ.get("SMAUGBOX_COPR_WEBHOOK", "")
    if not re.fullmatch(r"https://copr\.fedorainfracloud\.org/webhooks/github/\d+/[A-Za-z0-9-]+/smaugbox19/", hook):
        raise SystemExit("SMAUGBOX_COPR_WEBHOOK must contain the SmaugBox COPR build webhook URL.")
    payload = {
        "repository": {"clone_url": SOURCE},
        "ref": "refs/heads/main",
        "after": commit,
        # COPR uses the file list to select the package and 'after' to pin SCM.
        "commits": [{"added": [], "modified": ["packaging/sources.json"], "removed": []}],
    }
    request = Request(hook, json.dumps(payload).encode(), headers={
        "Content-Type": "application/json",
        "X-GitHub-Event": "push",
        "X-GitHub-Delivery": str(uuid.uuid4()),
    })
    try:
        with urlopen(request, timeout=30) as response:
            if response.read().strip() != b"OK":
                raise SystemExit("COPR did not acknowledge the build request.")
    except URLError as error:
        raise SystemExit(f"COPR webhook request failed: {getattr(error, 'code', 'network error')}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit")
    parser.add_argument("--force", action="store_true", help="rebuild an already submitted commit")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.commit):
        parser.error("commit must be a full Git SHA")
    existing = latest_build()
    building = existing
    active = {"pending", "starting", "running", "importing", "waiting", "forked"}
    if build_commit(existing) != args.commit or (args.force and existing["state"] not in active):
        submit(args.commit)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            building = latest_build()
            if building and building["id"] != (existing or {}).get("id") and build_commit(building) == args.commit:
                break
            time.sleep(3)
        else:
            raise SystemExit(f"COPR did not show a new build for {args.commit}.")
    build_id = building["id"]
    link = f"{COPR}/coprs/{OWNER}/{PROJECT}/build/{build_id}/"
    print(f"COPR build {build_id} for {args.commit}\n{link}", flush=True)
    deadline = time.monotonic() + 3000
    while time.monotonic() < deadline:
        state = api(f"build/{build_id}")["state"]
        if state == "succeeded":
            print("COPR build and packaged acceptance tests passed.")
            return
        if state not in active:
            raise SystemExit(f"COPR build {build_id} ended in state {state}.")
        time.sleep(20)
    raise SystemExit(f"COPR build {build_id} is still pending. See {link}")


if __name__ == "__main__":
    main()
