"""Copy Reflex's X and LinkedIn logins from this laptop's Postiz into Google Secret Manager.

    python3 ops/reflex/copy_keys.py              what it would do
    python3 ops/reflex/copy_keys.py --apply      both
    python3 ops/reflex/copy_keys.py --apply linkedin

Run the linkedin one after each reconnect in Postiz (every 60 days): the cloud then uses
that same login, so its permissions are Postiz's own. Values travel on stdin only and are
never printed; a secret whose newest version is already the same is left alone, and older
versions are disabled once a new one is in. LinkedIn is asked first whether the login works,
until when, and for what; one with other permissions than Postiz's is not stored. The
LinkedIn app's own id and secret stay on this laptop. Postiz is only read.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.lib.direct import LI_KEY, LI_ORG, X_KEYS, X_USER, introspect, scope_problem  # noqa: E402

READER = "reflex-poster-sa"             # reflex-poster only; the other posters run as facades-poster-sa


def env(name: str) -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise SystemExit(f"{name} is not in .env")


def postiz_token(provider: str, account: str) -> str:
    sql = (f"select token from \"Integration\" where \"providerIdentifier\" = '{provider}' and \"internalId\" = '{account}' "
           "and \"deletedAt\" is null")
    out = subprocess.run(["docker", "exec", "postiz-postgres", "psql", "-U", "postiz-user", "-d", "postiz-db-local", "-At",
                          "-c", sql], capture_output=True, text=True, check=True).stdout.split()
    if len(out) != 1:
        raise SystemExit(f"expected one {provider} login for Reflex in Postiz, found {len(out)}")
    return out[0]


def gcloud(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["gcloud", *args, f"--project={env('GCP_PROJECT')}"], input=stdin, capture_output=True, text=True)


def put(name: str, value: str) -> str:
    if not value or any(c.isspace() for c in value):
        raise SystemExit(f"{name}: no usable value")
    if gcloud("secrets", "describe", name).returncode and gcloud(
            "secrets", "create", name, "--replication-policy=automatic").returncode:
        raise SystemExit(f"{name}: could not create the secret")
    if gcloud("secrets", "versions", "access", "latest", f"--secret={name}").stdout == value:
        print(f"  {name}: already up to date")
    elif gcloud("secrets", "versions", "add", name, "--data-file=-", stdin=value).returncode:
        raise SystemExit(f"{name}: could not add the version")
    else:
        print(f"  {name}: new version added")
    out = gcloud("secrets", "versions", "list", name, "--filter=state=enabled", "--sort-by=~createTime",
                 "--format=value(name.basename())")
    versions = out.stdout.split()
    if out.returncode or not versions:
        raise SystemExit(f"{name}: could not list its versions")
    for old in versions[1:]:
        if gcloud("secrets", "versions", "disable", old, f"--secret={name}").returncode:
            print(f"  {name}: could not disable old version {old}")
    if gcloud("secrets", "add-iam-policy-binding", name, "--role=roles/secretmanager.secretAccessor",
              f"--member=serviceAccount:{READER}@{env('GCP_PROJECT')}.iam.gserviceaccount.com").returncode:
        raise SystemExit(f"{name}: could not let the poster read it")
    return versions[0]


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--apply"]
    which = args or ["x", "linkedin"]
    if set(which) - {"x", "linkedin"}:
        raise SystemExit(__doc__)
    if "--apply" not in sys.argv:
        print("would copy:", ", ".join([*(X_KEYS if "x" in which else ()), *((LI_KEY,) if "linkedin" in which else ())]))
        return
    if "x" in which:
        token, secret = postiz_token("x", X_USER).split(":")
        for name, value in zip(X_KEYS, (env("X_API_KEY"), env("X_API_SECRET"), token, secret)):
            put(name, value)
    if "linkedin" in which:
        token = postiz_token("linkedin-page", LI_ORG)
        login = introspect(env("LINKEDIN_CLIENT_ID"), env("LINKEDIN_CLIENT_SECRET"), token)
        if odd := scope_problem(login["scopes"]):
            raise SystemExit(f"not stored, its permissions differ from Postiz's: {odd}")
        login = {"secret_version": put(LI_KEY, token), **login}
        if gcloud("storage", "cp", "-", f"gs://{env('GCP_PROJECT')}-gtm-videos/status/linkedin_login.json",
                  "--content-type=application/json", stdin=json.dumps(login)).returncode:
            raise SystemExit("the login is stored, but its end date could not be saved: run this again")
        print(f"  the LinkedIn login ends {login['expires_at']}")


if __name__ == "__main__":
    main()
