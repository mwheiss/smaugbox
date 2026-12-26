#!/usr/bin/env python3
"""Refresh authenticated PGDG source pins or assemble the locked COPR SRPM."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
LOCK = PACKAGING / "sources.json"
INDEX = "https://dnf-srpms.postgresql.org/srpms/19/redhat/rhel-10-x86_64/"
KEY_URL = "https://download.postgresql.org/pub/repos/yum/keys/PGDG-RPM-GPG-KEY-RHEL"
KEY_FINGERPRINT = "D4BF08AE67A0B4C7A1DBCCD240BCA2B408B40D20"
PACKAGES = {
    "postgresql19": re.compile(r"postgresql19-(19\.\d+)-(\d+)PGDG\.rhel10\.(\d+)\.src\.rpm"),
    "pgvector_19": re.compile(r"pgvector_19-(\d+\.\d+\.\d+)-(\d+)PGDG\.rhel10\.(\d+)\.src\.rpm"),
}
PGDG_PATCHES = (
    "postgresql-19-rpm-pgsql.patch",
    "postgresql-19-conf.patch",
    "postgresql-19-var-run-socket.patch",
    "postgresql-19-perl-rpath.patch",
)


class SourceIndex(HTMLParser):
    def __init__(self):
        super().__init__()
        self.filenames = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.filenames.add(href)


def version(package, filename):
    match = PACKAGES[package].fullmatch(filename)
    if not match:
        raise ValueError(f"Unexpected {package} SRPM filename: {filename}")
    return match.groups()


def order(package, filename):
    release_version, release, el_minor = version(package, filename)
    return tuple(map(int, release_version.split("."))), int(release), int(el_minor)


def download(url, path):
    with urlopen(url, timeout=60) as response, path.open("wb") as file:
        shutil.copyfileobj(response, file)


def prepare_keyring(scratch):
    key = scratch / "pgdg.asc"
    download(KEY_URL, key)
    gpg_home = scratch / "gnupg"
    gpg_home.mkdir(mode=0o700)
    details = subprocess.check_output(
        ["gpg", "--no-options", "--batch", "--homedir", str(gpg_home),
         "--with-colons", "--show-keys", str(key)], text=True,
    )
    fingerprints = [line.split(":")[9] for line in details.splitlines()
                    if line.startswith("fpr:")]
    if not fingerprints or fingerprints[0] != KEY_FINGERPRINT:
        raise ValueError("The PGDG signing key fingerprint changed")
    # Export only the pinned key, even if the published file gains other keys.
    subprocess.run(
        ["gpg", "--no-options", "--batch", "--homedir", str(gpg_home), "--import", str(key)],
        check=True,
    )
    key.write_bytes(subprocess.check_output(
        ["gpg", "--no-options", "--batch", "--homedir", str(gpg_home),
         "--armor", "--export", KEY_FINGERPRINT],
    ))
    rpmdb = scratch / "rpmdb"
    rpmdb.mkdir()
    subprocess.run(["rpmkeys", "--dbpath", str(rpmdb), "--import", str(key)], check=True)
    return rpmdb


def verified_source(package, filename, scratch, rpmdb, sha256=None):
    version(package, filename)
    path = scratch / filename
    download(INDEX + filename, path)
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if sha256 is not None and digest != sha256:
        raise ValueError(f"SHA-256 mismatch for {filename}")
    result = subprocess.check_output(
        ["rpmkeys", "--dbpath", str(rpmdb), "--checksig", str(path)], text=True,
    )
    if "signatures OK" not in result:
        raise ValueError(f"Missing PGDG signature for {filename}")
    signed_name = subprocess.check_output(
        ["rpm", "--dbpath", str(rpmdb), "-qp", "--qf",
         "%{NAME}-%{VERSION}-%{RELEASE}.src.rpm", str(path)], text=True,
    )
    if signed_name != filename:
        raise ValueError(f"Signed RPM identity differs from {filename}")
    print(f"Verified PGDG signature and SHA-256 {digest} for {filename}", flush=True)
    return path, digest


def refresh(lock, scratch):
    with urlopen(INDEX, timeout=30) as response:
        index = SourceIndex()
        index.feed(response.read().decode())
    updated = {}
    rpmdb = None
    for package, pattern in PACKAGES.items():
        pinned = lock[package]
        candidates = [name for name in index.filenames if pattern.fullmatch(name)]
        if not candidates:
            raise ValueError(f"No {package} sources found in {INDEX}")
        latest = max(candidates, key=lambda name: order(package, name))
        if order(package, latest) <= order(package, pinned["filename"]):
            updated[package] = pinned
            continue
        if rpmdb is None:
            rpmdb = prepare_keyring(scratch)
        _, digest = verified_source(package, latest, scratch, rpmdb)
        updated[package] = {"filename": latest, "sha256": digest}
    if updated != lock:
        LOCK.write_text(json.dumps(updated, indent=2) + "\n")
    else:
        print("PGDG source pins are current.")


def extract_rpm(path, target):
    target.mkdir()
    with subprocess.Popen(["rpm2cpio", str(path)], stdout=subprocess.PIPE) as archive:
        subprocess.run(["cpio", "-id", "--quiet", "--no-absolute-filenames"],
                       stdin=archive.stdout, cwd=target, check=True)
        if archive.wait() != 0:
            raise RuntimeError(f"Could not extract {path.name}")


def source_rpm(lock, scratch, outdir):
    rpmdb = prepare_keyring(scratch)
    source_dir = scratch / "SOURCES"
    source_dir.mkdir()
    versions = {}
    for package, label in (("postgresql19", "postgres"), ("pgvector_19", "vector")):
        info = lock[package]
        path, _ = verified_source(package, info["filename"], scratch, rpmdb, info["sha256"])
        extracted = scratch / label
        extract_rpm(path, extracted)
        release_version, release, el_minor = version(package, path.name)
        versions[f"{label}_version"] = release_version
        versions[f"{label}_release"] = release
        versions[f"{label}_el_minor"] = el_minor
        patches = {patch.name for patch in extracted.glob("*.patch")}
        expected = set(PGDG_PATCHES) if label == "postgres" else set()
        if patches != expected:
            raise ValueError(f"The PGDG {package} patch list changed: {sorted(patches)}")
        for patch in sorted(patches):
            shutil.copyfile(extracted / patch, source_dir / patch)

    for source in (
        scratch / "postgres" / f"postgresql-{versions['postgres_version']}.tar.bz2",
        scratch / "postgres" / "postgresql-19-sysusers.conf",
        scratch / "vector" / f"v{versions['vector_version']}.tar.gz",
        PACKAGING / "hnsw-32k.patch",
        PACKAGING / "postgresql-19-regress-32k.patch",
        PACKAGING / "pgvector-32k-tests.patch",
        PACKAGING / "ivfflat-32k.patch",
        PACKAGING / "ivfflat-32k-tests.patch",
        PACKAGING / "smaugbox19.service",
        ROOT / "tests" / "regress.sh",
        ROOT / "tests" / "build-stock.sh",
        ROOT / "tests" / "upgrade.py",
        ROOT / "tests" / "validate.py",
    ):
        shutil.copyfile(source, source_dir / source.name)

    spec = scratch / "smaugbox19.spec"
    macros = "".join(f"%global {key} {value}\n" for key, value in versions.items())
    spec.write_text(macros + (PACKAGING / spec.name).read_text())
    outdir = outdir.resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["rpmbuild", "-bs", "--define", f"_topdir {scratch}",
         "--define", f"_srcrpmdir {outdir}", str(spec)],
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("refresh")
    srpm = actions.add_parser("srpm")
    srpm.add_argument("--outdir", type=Path, default=ROOT / "build")
    args = parser.parse_args()
    lock = json.loads(LOCK.read_text())
    with tempfile.TemporaryDirectory(prefix="smaugbox-srpm-") as directory:
        scratch = Path(directory)
        if args.action == "refresh":
            refresh(lock, scratch)
        else:
            source_rpm(lock, scratch, args.outdir)


if __name__ == "__main__":
    main()
