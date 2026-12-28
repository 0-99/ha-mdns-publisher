"""Check Dependabot's tested commit using read-only GitHub API calls.

Only a fully verified PR produces outputs for the separate merge job.
An ineligible PR exits normally with no outputs. API failures fail the job.
"""

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# GitHub.com REST account ID for dependabot[bot], the expected PR and commit author.
DEPENDABOT_ID = 49699333


def api(path, **fields):
    args = ["gh", "api", "--method", "GET", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    for key, value in fields.items():
        args.extend(["--raw-field", f"{key}={value}"])
    return json.loads(subprocess.check_output(args))


def skip(message):
    print(message)
    sys.exit(0)


def test_version(sha):
    # Match the entire file. Extra dependencies, pip directives, URL
    # references and pre-release versions all require manual review.
    data = api("contents/tests/requirements.txt", ref=sha)
    content = base64.b64decode(data["content"])
    pin = re.fullmatch(rb"zeroconf==([0-9]+)\.([0-9]+)\.([0-9]+)\n", content)
    if not pin:
        skip("Expected a single stable Zeroconf test pin.")
    return tuple(map(int, pin.groups()))


def main():
    """Match the completed test run to the open PR before authorizing a merge."""
    repo = os.environ["GITHUB_REPOSITORY"]
    owner, name = repo.split("/", 1)
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    run = event["workflow_run"]

    # workflow_run matches by display name. Confirm the exact workflow file too.
    if run["path"] != ".github/workflows/tests.yml":
        skip("Only the repository test workflow can authorize a merge.")

    branch = run["head_branch"]
    head = run["head_sha"]
    # Dependabot uses this prefix for the pip ecosystem in dependabot.yml.
    # The PR and commit account checks below establish provenance.
    if not branch.startswith("dependabot/pip/"):
        skip("Only Python test dependency updates are eligible.")

    # main is the only merge target.
    candidates = api("pulls", state="open", head=f"{owner}:{branch}", base="main")
    if len(candidates) != 1:
        skip("The tested branch does not identify a single open PR into main.")

    pr = candidates[0]
    repo_id = event["repository"]["id"]
    if (pr["user"]["id"] != DEPENDABOT_ID or pr["draft"]
        or pr["head"]["repo"]["id"] != repo_id
        or pr["base"]["repo"]["id"] != repo_id or pr["base"]["ref"] != "main"
        or pr["head"]["ref"] != branch or pr["head"]["sha"] != head):
        skip("The open PR does not match the Dependabot workflow run.")

    base = api("branches/main")["commit"]["sha"]
    # Compare fixed SHAs so a push during verification cannot change which
    # commits or files are checked. Collect every page, even for large PRs.
    pages = json.loads(subprocess.check_output([
        "gh", "api", "--method", "GET", "--paginate", "--slurp",
        f"repos/{repo}/compare/{base}...{head}", "--raw-field", "per_page=100",
    ]))
    comparison = pages[0]
    if (comparison["status"] != "ahead"
        or comparison["merge_base_commit"]["sha"] != base):
        skip("The tested PR commit is not based on the current main.")

    commits = [commit for page in pages for commit in page["commits"]]
    commit_shas = {commit["sha"] for commit in commits}
    if (len(commit_shas) != len(commits) or len(commits) != comparison["ahead_by"]
        or head not in commit_shas):
        skip("GitHub did not return the complete set of commits for the tested PR.")

    # GitHub returns the file list for the entire comparison on the first page.
    if [(item["filename"], item["status"]) for item in comparison["files"]] != [
        ("tests/requirements.txt", "modified")
    ]:
        skip("Only changes to the existing test requirements file are eligible.")

    # A valid signature can come from a contributor's key. Use GitHub's
    # documented signing-key flag to verify that GitHub signed each commit.
    signature_query = """
    query($owner: String!, $name: String!, $sha: GitObjectID!) {
      repository(owner: $owner, name: $name) {
        object(oid: $sha) {
          ... on Commit { signature { isValid wasSignedByGitHub } }
        }
      }
    }
    """
    for commit in commits:
        sha = commit["sha"]
        if (commit["author"] or {}).get("id") != DEPENDABOT_ID:
            skip(f"Commit {sha} was not authored by Dependabot.")

        signing_result = json.loads(subprocess.check_output([
            "gh", "api", "graphql", "--raw-field", f"query={signature_query}",
            "--raw-field", f"owner={owner}", "--raw-field", f"name={name}",
            "--raw-field", f"sha={sha}",
        ]))
        signed_commit = signing_result["data"]["repository"]["object"] or {}
        signature = signed_commit.get("signature") or {}
        if not (signature.get("isValid") and signature.get("wasSignedByGitHub")):
            skip(f"Commit {sha} does not have a verified GitHub signature.")

    old, new = test_version(base), test_version(head)
    if new[0] != old[0] or new <= old:
        skip("Only minor and patch upgrades are eligible.")

    # A successful run may contain skipped jobs. Require the explicit
    # aggregate from this exact attempt, including when jobs are paginated.
    checks_path = f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    check_results = subprocess.check_output([
        "gh", "api", "--method", "GET", "--paginate",
        f"repos/{repo}/{checks_path}", "--raw-field", "per_page=100",
        "--jq", '.jobs[] | select(.name == "PR checks") | .conclusion',
    ], text=True).splitlines()
    if check_results != ["success"]:
        skip("The 'PR checks' job must pass.")

    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"number={pr['number']}", f"head={head}", f"base={base}", sep="\n", file=output)


if __name__ == "__main__":
    main()
