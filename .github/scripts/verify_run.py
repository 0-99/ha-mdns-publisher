"""Look up the read-only checks that preceded a stable tag push."""

import json
import os
import re
import subprocess


def api(path):
    raw = subprocess.check_output(["gh", "api", "repos/{owner}/{repo}/" + path], text=True)
    return json.loads(raw)


def verified(tag, sha, repository, owner):
    # A tag message alone is never evidence. Resolve the annotation and
    # compare its target with the push before following the numeric run ID.
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        return False
    ref = api(f"git/ref/tags/{tag}")["object"]
    if ref["type"] != "tag":
        return False
    annotation = api("git/tags/" + ref["sha"])
    target = annotation["object"]
    if target["type"] != "commit" or target["sha"] != sha or annotation["tag"] != tag:
        return False
    # GitHub can include the armored signature in the message. Only
    # reuse checks when GitHub verified the tag and the caller matches.
    # Direct or unsigned tags still go through the full test suite.
    if annotation.get("verification", {}).get("verified") is not True:
        return False
    message = annotation["message"].partition("\n-----BEGIN SSH SIGNATURE-----")[0]
    match = re.fullmatch(rf"Release {re.escape(tag)}\n\nTriggered-by: @([\w-]+)\n"
                         r"Validation-run: ([0-9]+)", message.strip())
    if not match:
        return False

    # The dispatch SHA can differ from the selected historical commit.
    # Check the job names, which the workflow derives from validated inputs.
    caller, run_id = match.groups()
    path = "actions/runs/" + run_id
    run = api(path)
    if not (run["path"] == ".github/workflows/stable.yml"
            and run["event"] == "workflow_dispatch" and run["run_attempt"] == 1
            and run["head_branch"] == "main" and run["head_repository"]["full_name"] == repository
            and str(run["actor"]["id"]) == owner and run["actor"]["login"] == caller):
        return False

    jobs = api(path + "/jobs")["jobs"]
    # The tag job can still be finishing when the push event arrives.
    # The reusable workflow's aggregate gate must already have succeeded.
    return (any(job["name"] == f"checks / Validate {sha}" and job["conclusion"] == "success"
                for job in jobs)
            and any(job["name"] == f"Tag {tag} at {sha}" and job["status"] in ("in_progress", "completed")
                    for job in jobs))


if __name__ == "__main__":
    try:
        passed = verified(os.environ["GITHUB_REF_NAME"], os.environ["GITHUB_SHA"],
                          os.environ["GITHUB_REPOSITORY"], os.environ["OWNER_ID"])
    except (subprocess.CalledProcessError, ValueError, KeyError, TypeError):
        print("Unable to confirm earlier checks. Running the full suite.")
        passed = False
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"verified={str(passed).lower()}", file=output)
