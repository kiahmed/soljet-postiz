#!/usr/bin/env python3
"""Prune old Postiz posts + their uploaded images.

Postiz has no retention of its own: a UI delete is only a soft delete and the
image files are never removed. This hard-deletes everything older than
PRUNE_DAYS (default 14 — bin/ga_weekly.py recounts the previous week, so do
not go below 14):

  - "Post" rows whose publishDate is past the cutoff (any state, soft-deleted
    included) plus their "Errors" / "Comments" / "TagsPosts" rows.
    Kept: live drafts, recurring posts (intervalInDays), anything scheduled.
  - "Media" rows past the cutoff that no remaining post (image or inline
    content), saved set, signature, channel avatar or user/app picture still
    points at — and their files under /uploads. That includes media-library
    uploads never attached to a post: they go after PRUNE_DAYS too.

It only touches Postiz's local records; nothing is deleted on LinkedIn / X.
The posted log (data/posted_log.sqlite) is the dedupe record and is NOT pruned.

Dry-run by default; --apply to delete. The `pruner` compose service runs it daily;
it also runs by hand on the host (both reach the siblings with `docker exec`).

  bin/prune.py                 # show what would go
  bin/prune.py --apply         # delete
  bin/prune.py --days 21 --apply
"""
import argparse
import os
import re
import subprocess
import sys

PG_CONTAINER = os.environ.get("POSTIZ_PG_CONTAINER", "postiz-postgres")
PG_USER = os.environ.get("POSTIZ_PG_USER", "postiz-user")
PG_DB = os.environ.get("POSTIZ_PG_DB", "postiz-db-local")
APP_CONTAINER = os.environ.get("POSTIZ_CONTAINER", "postiz")
UPLOAD_DIR = "/uploads"
MIN_DAYS = 14

# Only ever rm a path of this exact shape (what Postiz's local storage writes).
_REL = re.compile(r"\d{4}/\d{2}/\d{2}/[A-Za-z0-9_-][A-Za-z0-9._-]*")


def upload_file(url: str) -> str | None:
    """Media.path / thumbnail URL -> absolute file inside the Postiz container,
    or None if it is not a plain local-upload path."""
    if not url or "/uploads/" not in url:
        return None
    rel = url.split("/uploads/", 1)[1].split("?", 1)[0]
    if not _REL.fullmatch(rel) or ".." in rel:
        return None
    return f"{UPLOAD_DIR}/{rel}"


def build_sql(days: int, apply: bool) -> str:
    cut = f"now() - interval '{int(days)} days'"
    return f"""
\\set ON_ERROR_STOP on
begin;
create temp table _p on commit drop as
  select id from "Post"
  where coalesce("publishDate", "createdAt") < {cut}
    and "intervalInDays" is null
    and not (state = 'DRAFT' and "deletedAt" is null);
delete from "Errors"    where "postId" in (select id from _p);
delete from "Comments"  where "postId" in (select id from _p);
delete from "TagsPosts" where "postId" in (select id from _p);
delete from "Post"      where id in (select id from _p);
create temp table _m on commit drop as
  select m.id, m.path, coalesce(m.thumbnail, '') as thumbnail from "Media" m
  where m."createdAt" < {cut}
    and not exists (select 1 from "Post" p
                    where p.image is not null
                      and (position(m.id in p.image) > 0 or position(m.path in p.image) > 0))
    and not exists (select 1 from "Post" p where position(m.path in p.content) > 0)
    and not exists (select 1 from "Sets" s where position(m.path in s.content) > 0)
    and not exists (select 1 from "Signatures" g where position(m.path in g.content) > 0)
    and not exists (select 1 from "Integration" i where i.picture = m.path)
    and not exists (select 1 from "User" u where u."pictureId" = m.id)
    and not exists (select 1 from "OAuthApp" o where o."pictureId" = m.id)
    and not exists (select 1 from "SocialMediaAgency" a where a."logoId" = m.id);
delete from "Media" where id in (select id from _m);
select 'posts=' || (select count(*) from _p);
select 'media=' || (select count(*) from _m);
select 'file=' || path from _m;
select 'file=' || thumbnail from _m where thumbnail <> '';
{"commit" if apply else "rollback"};
"""


def _psql(sql: str) -> str:
    r = subprocess.run(
        ["docker", "exec", "-i", PG_CONTAINER, "psql", "-U", PG_USER, "-d", PG_DB, "-q", "-t", "-A"],
        input=sql, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"psql failed: {r.stderr.strip()[:400]}")
    return r.stdout


def _rm_files(files: list[str]) -> None:
    if not files:
        return
    r = subprocess.run(["docker", "exec", "-i", APP_CONTAINER, "xargs", "-0", "rm", "-f", "--"],
                       input="\0".join(files), capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"rm failed: {r.stderr.strip()[:400]}")
    subprocess.run(["docker", "exec", APP_CONTAINER, "find", UPLOAD_DIR, "-mindepth", "1",
                    "-type", "d", "-empty", "-delete"], capture_output=True, timeout=120)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=int(os.environ.get("PRUNE_DAYS") or MIN_DAYS))
    ap.add_argument("--apply", action="store_true", help="actually delete (default: dry-run)")
    args = ap.parse_args()
    if args.days < MIN_DAYS:
        print(f"[prune] refusing --days {args.days}: minimum is {MIN_DAYS} (weekly report)", file=sys.stderr)
        return 2

    out = _psql(build_sql(args.days, args.apply))
    counts, files, skipped = {}, [], 0
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k in ("posts", "media"):
            counts[k] = int(v)
        elif k == "file":
            f = upload_file(v)
            if f:
                files.append(f)
            else:
                skipped += 1
    files = sorted(set(files))
    if args.apply:
        _rm_files(files)
        _psql('vacuum (analyze) "Post", "Errors", "Media";')
    mode = "deleted" if args.apply else "would delete (dry-run)"
    print(f"[prune] {mode}: older than {args.days}d — {counts.get('posts', 0)} posts, "
          f"{counts.get('media', 0)} media rows, {len(files)} files"
          + (f" ({skipped} non-local paths left alone)" if skipped else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
