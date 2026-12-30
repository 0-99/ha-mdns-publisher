"""Publish a Marketplace archive from a tested GitHub Actions checkout."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

STABLE = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
EDGE = re.compile(STABLE.pattern + r"-edge\.([0-9]+)")
ARCHIVE = "integration.zip"
MARKER = "<!-- hacs-edge-build -->"


def gh(*args):
    """Use the runner's authenticated CLI and fail closed on API errors."""
    return subprocess.check_output(["gh", *args], text=True).strip()


def package(version):
    """Write the version only into the archive, keeping the checkout clean."""
    manifest_path, = Path("custom_components").glob("*/manifest.json")
    root = manifest_path.parent
    manifest = json.loads(manifest_path.read_text())
    if manifest["domain"] != root.name:
        raise ValueError("Integration directory must match its domain")
    manifest["version"] = version
    archive = json.loads(Path("hacs.json").read_text())["filename"]
    # The attestation action and the publisher must use the same path.
    if archive != ARCHIVE or Path(archive).is_symlink():
        raise ValueError("Expected a regular integration.zip archive")
    # HACS extracts the asset into the integration directory itself.
    with ZipFile(archive, "w", ZIP_DEFLATED) as output:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            if path == manifest_path:
                output.writestr(path.name, json.dumps(manifest, indent=2) + "\n")
            else:
                output.write(path, path.relative_to(root))
    return archive


def stable_key(tag):
    return tuple(map(int, STABLE.fullmatch(tag).groups()))


def next_tag(previous, increment):
    """Start at zero and reset all components below the chosen one."""
    major, minor, patch = stable_key(previous or "v0.0.0")
    if increment == "major":
        return f"v{major + 1}.0.0"
    if increment == "minor":
        return f"v{major}.{minor + 1}.0"
    if increment == "patch":
        return f"v{major}.{minor}.{patch + 1}"
    raise ValueError("Expected major, minor or patch")


def edge_tag(previous, number):
    # A development build of the next patch sorts above the current stable release and
    # below any subsequent stable release, including a minor or major bump.
    return f"{next_tag(previous, 'patch')}-edge.{number}"


def obsolete_edge_builds(releases):
    """Only prune marked, published prereleases with our exact tag format."""
    builds = [
        item["tag_name"] for item in releases
        if item["prerelease"] and not item["draft"]
        and EDGE.fullmatch(item["tag_name"])
        and MARKER in (item["body"] or "")
    ]
    builds.sort(key=lambda tag: tuple(map(int, EDGE.fullmatch(tag).groups())), reverse=True)
    # The snapshot predates publication. Two previous builds plus the new
    # one make three, even when a stable release changed the version prefix.
    return builds[2:]


def tag_commit(tag):
    """Resolve the exact tag ref, including annotated tags, without branch fallback."""
    obj = json.loads(gh("api", "repos/{owner}/{repo}/git/ref/tags/" + tag))["object"]
    if obj["type"] == "tag":
        obj = json.loads(gh("api", "repos/{owner}/{repo}/git/tags/" + obj["sha"]))["object"]
    if obj["type"] != "commit":
        raise ValueError("Expected a lightweight or annotated tag on a commit")
    return obj["sha"]


def eligible_revision(sha, *, edge):
    """Allow stable builds from main history, but only the latest Edge build."""
    main = gh("api", "repos/{owner}/{repo}/git/ref/heads/main", "--jq", ".object.sha")
    if main == sha:
        return True
    if edge:
        print("A newer main revision has superseded this build.")
        return False

    # Compare immutable SHAs with the release commit as the base. Only
    # "ahead" means main contains it. A side branch can be ahead of main
    # or diverged from it, even when both branches contain the same files.
    status = gh("api", f"repos/{{owner}}/{{repo}}/compare/{sha}...{main}", "--jq", ".status")
    if status != "ahead":
        raise ValueError("Stable releases require a commit in main history")
    return True


def release_history():
    """Use the same stable version baseline before tagging and publishing."""
    pages = json.loads(gh("api", "--paginate", "--slurp", "repos/{owner}/{repo}/releases?per_page=100"))
    releases = [item for page in pages for item in page]
    stable = [item["tag_name"] for item in releases if not item["draft"]
              and not item["prerelease"] and STABLE.fullmatch(item["tag_name"])]
    previous = max(stable, key=stable_key, default=None)
    return releases, previous


def prepare_tag(increment, commit, head):
    """Pin the request to main at dispatch, even if another PR merges."""
    sha = (commit or head).lower()
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Provide a full commit SHA or leave the field blank")

    # Require the object itself to be a commit. An annotated tag object
    # would otherwise be peeled implicitly by merge-base.
    kind = subprocess.check_output(["git", "cat-file", "-t", sha], text=True)
    if kind.strip() != "commit":
        raise ValueError("Expected a commit")
    subprocess.run(["git", "merge-base", "--is-ancestor", sha, head], check=True)
    # A tag push uses the workflow at the target commit. Detect legacy
    # publishers before creating a protected tag they cannot release.
    if subprocess.run(["git", "grep", "-q", "-F", "actions/attest@", sha,
                       "--", ".github/workflows/publish.yml"]).returncode:
        raise ValueError("Selected commit predates archive attestations")
    _, previous = release_history()
    return next_tag(previous, increment), sha


def release_plan(ref, sha, number):
    """Resolve the release before packaging and again after signing."""
    edge = ref == "refs/heads/main"
    tag = ref.removeprefix("refs/tags/")
    if not edge and (tag == ref or not STABLE.fullmatch(tag)):
        raise ValueError("Expected main or a stable vMAJOR.MINOR.PATCH tag")

    # The tag can move while a run waits for tests or the publication queue.
    if not edge and tag_commit(tag) != sha:
        raise ValueError("Release tag no longer points to the tested revision")

    releases, previous = release_history()
    if edge:
        # A stable release during the delay already covers this commit.
        if previous and tag_commit(previous) == sha:
            return
        tag = edge_tag(previous, number)
        options = ["--prerelease", "--latest=false", "--target", sha,
                   "--title", f"Edge {tag} ({sha[:7]})",
                   "--notes", f"{MARKER}\nDevelopment build from {sha}."]
    else:
        if previous and stable_key(tag) <= stable_key(previous):
            raise ValueError("Stable versions must increase")
        options = ["--verify-tag"]
        if previous:
            options.extend(["--generate-notes", "--notes-start-tag", previous])
        else:
            # GitHub can pick an Edge tag when no starting tag is given.
            # The first stable release covers the entire history up to this tag.
            history = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/commits/{tag}"
            options.extend(["--title", tag, "--notes", f"**Full Changelog**: {history}"])

    return tag, options, releases


def prepare_archive(ref, sha, number):
    """Produce the only ZIP that may be signed and uploaded by this job."""
    plan = release_plan(ref, sha, number)
    if not plan or not eligible_revision(sha, edge=ref == "refs/heads/main"):
        return None
    tag, _, _ = plan
    package(tag[1:])
    return tag


def verified_archive(tag, ref, sha):
    """Require the bundle from this job and verify the actual upload bytes."""
    if tag != os.environ["PACKAGED_TAG"]:
        raise ValueError("Release version changed after packaging")
    bundle = os.environ["ATTESTATION_BUNDLE"]
    if not bundle or not Path(bundle).is_file():
        raise ValueError("Missing attestation bundle")
    repo = os.environ["GITHUB_REPOSITORY"]
    # The reusable workflow is the signer. Edge builds originate on main,
    # while stable builds originate on their version tag.
    gh("attestation", "verify", ARCHIVE, "--bundle", bundle, "--repo", repo,
       "--signer-workflow", f"{repo}/.github/workflows/publish.yml",
       "--source-ref", ref, "--source-digest", sha)
    return ARCHIVE


def publish(ref, sha, number):
    plan = release_plan(ref, sha, number)
    if not plan:
        return
    tag, options, releases = plan
    edge = ref == "refs/heads/main"
    archive = verified_archive(tag, ref, sha)
    # Resolve both refs again just before the write. A missing ref or API
    # failure raises, so cleanup never runs after an incomplete publication.
    if not edge and tag_commit(tag) != sha:
        raise ValueError("Release tag moved while packaging")
    if not eligible_revision(sha, edge=edge):
        return
    gh("release", "create", tag, archive, *options)
    # A stable release can target an older commit than the latest Edge.
    # Only a successful Edge publication advances the retention window.
    if edge:
        for old in obsolete_edge_builds(releases):
            gh("release", "delete", old, "--yes", "--cleanup-tag")


if __name__ == "__main__":
    if sys.argv[1:] == ["--prepare-tag"]:
        tag, sha = prepare_tag(os.environ["INCREMENT"], os.environ["COMMIT"], os.environ["GITHUB_SHA"])
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"tag={tag}", f"sha={sha}", sep="\n", file=output)
    elif sys.argv[1:] in (["--package"], ["--publish"]):
        args = (os.environ["GITHUB_REF"], os.environ["GITHUB_SHA"], int(os.environ["GITHUB_RUN_NUMBER"]))
        if sys.argv[1] == "--package":
            tag = prepare_archive(*args)
            if tag:
                with open(os.environ["GITHUB_OUTPUT"], "a") as output:
                    print(f"tag={tag}", file=output)
        else:
            publish(*args)
    else:
        raise SystemExit("Expected --prepare-tag, --package or --publish. An attestation is required.")
