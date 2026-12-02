"""Configure the CoCo GitHub baseline with an administrator at the terminal."""
import argparse
import json
import sys

from prompt_toolkit import Application, prompt
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import BufferControl, FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.shortcuts import choice

from .github_baseline import SetupError, apply_baseline, gh, parse_check, plan_baseline, repository_name


def pick_repository(names):
    """Filter by typing, then select directly with Up, Down and Enter."""
    if not names:
        raise SetupError("No administrable organization repositories found. Enter OWNER/REPO directly or create one.")
    selected = 0

    def reset(_):
        nonlocal selected
        selected = 0

    search = Buffer(on_text_changed=reset)
    keys = KeyBindings()
    height = 8

    def matches():
        terms = search.text.casefold().split()
        return [name for name in names if all(term in name.casefold() for term in terms)]

    def rows():
        filtered = matches()
        start = max(0, selected - height + 1)
        if not filtered:
            return [("", "  No matching repository")]
        return [
            ("reverse" if index == selected else "", f"{'> ' if index == selected else '  '}{name}\n")
            for index, name in enumerate(filtered[start:start + height], start)
        ]

    @keys.add("up")
    def up(_):
        nonlocal selected
        selected = max(0, selected - 1)

    @keys.add("down")
    def down(_):
        nonlocal selected
        selected = max(0, min(selected + 1, len(matches()) - 1))

    @keys.add("enter")
    def enter(event):
        filtered = matches()
        if filtered:
            event.app.exit(result=filtered[selected])

    @keys.add("escape")
    @keys.add("c-c")
    def cancel(event):
        event.app.exit(exception=KeyboardInterrupt)

    title = Window(FormattedTextControl("Select repository · type to filter · ↑ ↓ move · Enter select · Esc cancel"), height=1)
    field = Window(BufferControl(buffer=search), height=1)
    results = Window(FormattedTextControl(rows), height=height, wrap_lines=False)
    return Application(layout=Layout(HSplit([title, field, results]), focused_element=field),
                       key_bindings=keys).run()


def pick_target():
    action = choice("CoCo GitHub setup", options=[
        ("browse", "Search my administrable organization repositories"),
        ("enter", "Enter an existing OWNER/REPO"),
        ("create", "Create a new organization repository"),
        ("cancel", "Cancel"),
    ])
    if action == "cancel":
        raise KeyboardInterrupt
    if action == "browse":
        visible = gh("user/repos?sort=full_name&per_page=100", pages=True)
        eligible = sorted(repo["full_name"] for repo in visible if repo.get("permissions", {}).get("admin")
                          and repo["owner"]["type"] == "Organization" and not repo["archived"])
        if eligible:
            return pick_repository(eligible), None
        print("No administrable organization repositories found in the list.")
    target = repository_name(prompt("OWNER/REPO: ").strip())
    if action == "create":
        visibility = choice("Visibility", options=[("private", "Private · native queue requires Enterprise Cloud"),
                                                  ("public", "Public"), ("cancel", "Cancel")])
        if visibility == "cancel":
            raise KeyboardInterrupt
        return target, visibility
    return target, None


def _configuration(args):
    gate_app = args.gate_app
    if gate_app is None:
        gate_app = int(prompt("Integrate GitHub App ID: ").strip())
    if gate_app < 1:
        raise SetupError("The Integrate GitHub App ID must be positive.")
    checks = list(args.check)
    if not checks:
        while value := prompt("Business check CONTEXT=APP_ID (Enter finishes): ").strip():
            checks.append(value)
    pairs = [parse_check(check) for check in checks]
    if not pairs or len({name for name, _ in pairs}) != len(pairs):
        raise SetupError("Provide at least one business check and use distinct names.")
    return pairs, gate_app


def _confirm(message):
    if choice(message, options=[("cancel", "Cancel"), ("apply", "Confirm")], default="cancel") != "apply":
        raise KeyboardInterrupt


def _create_repository(name, visibility, checks, gate_prefix, gate_app, actor, apply):
    existing = gh(f"repos/{name}", missing=True)
    if existing is not None:
        if (existing["full_name"].casefold() != name.casefold()
                or existing["visibility"] != visibility):
            raise SetupError("An existing repository differs from the requested owner, name or visibility.")
        return True
    owner, repo = name.split("/")
    org = gh(f"orgs/{owner}")
    if org["login"].casefold() != owner.casefold():
        raise SetupError(f"GitHub redirected the organization to {org['login']}. Select it explicitly.")
    print(json.dumps({"repository": name, "visibility": visibility, "actor": actor,
                      "initialize": "GitHub organization default branch",
                      "business_checks": dict(checks), "gate_prefix": gate_prefix, "gate_app": gate_app,
                      "operations": ["create repository", "preview CoCo protection after creation"]},
                     indent=2, ensure_ascii=False))
    if not apply:
        return False
    _confirm(f"Create {name} ({visibility}) as {actor}?")
    if gh("user")["login"] != actor or gh(f"repos/{name}", missing=True) is not None:
        raise SetupError("GitHub state changed after preview. Run a fresh preview.")
    created = gh(f"orgs/{owner}/repos", method="POST",
                 body={"name": repo, "private": visibility == "private", "auto_init": True})
    if created["full_name"].casefold() != name.casefold() or created["visibility"] != visibility:
        raise SetupError("GitHub returned a repository or visibility different from the approved creation. Inspect GitHub.")
    print(f"Created {created['html_url']}")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument("--repo", help="existing OWNER/REPO on github.com")
    targets.add_argument("--create", help="create an organization OWNER/REPO if absent")
    parser.add_argument("--visibility", choices=("private", "public"), help="required with --create")
    parser.add_argument("--gate-app", type=int, help="Integrate GitHub App ID")
    parser.add_argument("--gate-prefix", default="CoCo promotion gate", help="project policy's promotion gate prefix")
    parser.add_argument("--check", action="append", default=[], metavar="CONTEXT=APP_ID",
                        help="required business check and its App ID; repeat to add checks")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="present terminal confirmation after preview")
    mode.add_argument("--dry-run", action="store_true", help="read and preview without changes")
    args = parser.parse_args()
    if bool(args.create) != bool(args.visibility):
        parser.error("--create and --visibility must be supplied together.")
    if not args.gate_prefix.strip() or args.gate_prefix != args.gate_prefix.strip():
        parser.error("--gate-prefix must be nonempty and have no surrounding whitespace.")
    wizard = not (args.repo or args.create)
    tty = sys.stdin.isatty() and sys.stdout.isatty()
    apply = args.apply or (wizard and not args.dry_run)
    if not tty and (wizard or apply or args.gate_app is None or not args.check):
        parser.error("Use a terminal for the wizard or apply. Headless preview requires a target, --gate-app and --check.")

    try:
        actor = gh("user")["login"]
        if wizard:
            name, visibility = pick_target()
        else:
            name, visibility = repository_name(args.repo or args.create), args.visibility
        checks, gate_app = _configuration(args)
        gate_prefix = args.gate_prefix
        if visibility and not _create_repository(name, visibility, checks, gate_prefix, gate_app, actor, apply):
            return
        plan = plan_baseline(name, checks, gate_prefix, gate_app)
        print(json.dumps({"actor": actor, **plan.preview()}, indent=2, ensure_ascii=False))
        if apply and plan.operations:
            _confirm(f"Apply only to {plan.name} · refs/heads/{plan.branch} · as {actor}?")
            apply_baseline(plan, checks, gate_prefix, gate_app, actor)
            print(f"Verified both protection layers for {plan.name} · refs/heads/{plan.branch}")
        elif tty and not plan.operations:
            print("GitHub readback matches the baseline.")
    except (KeyboardInterrupt, EOFError):
        print("Cancelled.", file=sys.stderr)
        raise SystemExit(130) from None
    except (SetupError, OSError, ValueError) as exc:
        print(f"GitHub setup: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
