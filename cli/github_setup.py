"""Configure the CoCo GitHub baseline with an administrator at the terminal."""
import argparse
import json
import sys

from .github_baseline import SetupError, apply_baseline, gh, parse_check, plan_baseline, repository_name


class _StepBack(Exception):
    pass


def _choose(title, options, *, default=None, allow_back=False):
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import FormattedTextControl, HSplit, Layout, Window

    selected = next((index for index, (value, _) in enumerate(options) if value == default), 0)
    keys = KeyBindings()

    def rows():
        return [
            ("reverse" if index == selected else "", f"{'> ' if index == selected else '  '}{label}\n")
            for index, (_, label) in enumerate(options)
        ]

    @keys.add("up")
    def up(_):
        nonlocal selected
        selected = max(0, selected - 1)

    @keys.add("down")
    def down(_):
        nonlocal selected
        selected = min(selected + 1, len(options) - 1)

    @keys.add("enter")
    def enter(event):
        event.app.exit(result=options[selected][0])

    @keys.add("escape", eager=True)
    def escape(event):
        event.app.exit(exception=_StepBack() if allow_back else KeyboardInterrupt())

    @keys.add("c-c")
    def cancel(event):
        event.app.exit(exception=KeyboardInterrupt())

    @keys.add("c-d")
    def eof(event):
        event.app.exit(exception=EOFError())

    hint = "↑ ↓ move · Enter select · Esc back" if allow_back else "↑ ↓ move · Enter select · Esc cancel"
    header = Window(FormattedTextControl(f"{title} · {hint}"), height=1)
    body = Window(FormattedTextControl(rows, focusable=True), height=len(options), wrap_lines=False)
    app = Application(layout=Layout(HSplit([header, body]), focused_element=body), key_bindings=keys)
    app.ttimeoutlen = 0.05
    app.timeoutlen = 0.05
    return app.run()


def _prompt_line(message, *, allow_back=True):
    from prompt_toolkit import PromptSession
    from prompt_toolkit.key_binding import KeyBindings

    keys = KeyBindings()

    @keys.add("escape", eager=True)
    def back(event):
        event.app.exit(exception=_StepBack() if allow_back else KeyboardInterrupt())

    @keys.add("c-c")
    def cancel(event):
        event.app.exit(exception=KeyboardInterrupt())

    session = PromptSession(key_bindings=keys)
    session.app.ttimeoutlen = 0.05
    session.app.timeoutlen = 0.05
    return session.prompt(message)


def pick_repository(names):
    """Filter by typing, then select directly with Up, Down and Enter."""
    from prompt_toolkit import Application
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import BufferControl, FormattedTextControl, HSplit, Layout, Window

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

    @keys.add("escape", eager=True)
    def back(event):
        event.app.exit(exception=_StepBack())

    @keys.add("c-c")
    def cancel(event):
        event.app.exit(exception=KeyboardInterrupt())

    title = Window(FormattedTextControl("Select repository · type to filter · ↑ ↓ move · Enter select · Esc back"), height=1)
    field = Window(BufferControl(buffer=search), height=1)
    results = Window(FormattedTextControl(rows), height=height, wrap_lines=False)
    app = Application(layout=Layout(HSplit([title, field, results]), focused_element=field),
                      key_bindings=keys)
    app.ttimeoutlen = 0.05
    app.timeoutlen = 0.05
    return app.run()


def pick_target():
    while True:
        action = _choose("CoCo GitHub setup", options=[
            ("browse", "Search my administrable organization repositories"),
            ("enter", "Enter an existing OWNER/REPO"),
            ("create", "Create a new organization repository"),
            ("cancel", "Cancel"),
        ], allow_back=False)
        if action == "cancel":
            raise KeyboardInterrupt
        if action == "browse":
            visible = gh("user/repos?sort=full_name&per_page=100", pages=True)
            eligible = sorted(repo["full_name"] for repo in visible if repo.get("permissions", {}).get("admin")
                              and repo["owner"]["type"] == "Organization" and not repo["archived"])
            if eligible:
                try:
                    return pick_repository(eligible), None
                except _StepBack:
                    continue
            print("No administrable organization repositories found in the list.")
        while True:
            try:
                target = repository_name(_prompt_line("OWNER/REPO: ", allow_back=True).strip())
            except _StepBack:
                break
            if action == "create":
                try:
                    visibility = _choose("Visibility", options=[
                        ("private", "Private · native queue requires Enterprise Cloud"),
                        ("public", "Public"),
                        ("cancel", "Cancel"),
                    ], allow_back=True)
                except _StepBack:
                    continue
                if visibility == "cancel":
                    raise KeyboardInterrupt
                return target, visibility
            return target, None


def _configuration(args, *, force_prompt=False):
    while True:
        gate_app = args.gate_app if args.tier == "tier3" else None
        prompt_gate = args.tier == "tier3" and (force_prompt or gate_app is None)
        if prompt_gate:
            gate_app = int(_prompt_line("Integrate GitHub App ID: ", allow_back=True).strip())
        if gate_app is not None and gate_app < 1:
            raise SetupError("The Integrate GitHub App ID must be positive.")
        checks = [] if force_prompt else list(args.check)
        if not checks:
            try:
                while value := _prompt_line("Business check CONTEXT=APP_ID (Enter finishes): ", allow_back=True).strip():
                    checks.append(value)
            except _StepBack:
                if prompt_gate:
                    continue
                raise
        pairs = [parse_check(check) for check in checks]
        if not pairs or len({name for name, _ in pairs}) != len(pairs):
            raise SetupError("Provide at least one business check and use distinct names.")
        return pairs, gate_app


def _confirm(message):
    if _choose(message, options=[("cancel", "Cancel"), ("apply", "Confirm")], default="cancel", allow_back=True) != "apply":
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
    parser.add_argument("--tier", choices=("tier3", "tier2"), default="tier3",
                        help="protection baseline, with explicit administrator approval for Tier 2")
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
    if args.tier == "tier3" and (not args.gate_prefix.strip() or args.gate_prefix != args.gate_prefix.strip()):
        parser.error("--gate-prefix must be nonempty and have no surrounding whitespace.")
    wizard = not (args.repo or args.create)
    tty = sys.stdin.isatty() and sys.stdout.isatty()
    apply = args.apply or (wizard and not args.dry_run)
    has_config_prompt = (args.tier == "tier3" and args.gate_app is None) or not args.check
    if not tty and (wizard or apply or has_config_prompt):
        parser.error("Use a terminal for the wizard or apply. Headless preview needs a target and --check, "
                     "plus --gate-app for Tier 3.")

    try:
        actor = gh("user")["login"]
        gate_prefix = args.gate_prefix
        force_config_prompt = False
        name = visibility = None
        checks = gate_app = None
        step = "target" if wizard else "config"
        if not wizard:
            name, visibility = repository_name(args.repo or args.create), args.visibility
        while True:
            if step == "target":
                name, visibility = pick_target()
                step = "config"
            elif step == "config":
                try:
                    checks, gate_app = _configuration(args, force_prompt=force_config_prompt)
                except _StepBack:
                    force_config_prompt = False
                    if wizard:
                        step = "target"
                        continue
                    raise KeyboardInterrupt
                step = "apply"
            else:
                try:
                    if visibility and not _create_repository(name, visibility, checks, gate_prefix, gate_app, actor, apply):
                        return
                    plan = plan_baseline(name, checks, gate_prefix, gate_app, tier=args.tier)
                    print(json.dumps({"actor": actor, **plan.preview()}, indent=2, ensure_ascii=False))
                    if apply and plan.operations:
                        _confirm(f"Apply {plan.tier} to {plan.name} · refs/heads/{plan.branch} · as {actor}?")
                        apply_baseline(plan, checks, gate_prefix, gate_app, actor, tier=args.tier)
                        print(f"Verified {plan.tier} protection for {plan.name} · refs/heads/{plan.branch}")
                    elif tty and not plan.operations:
                        print("GitHub readback matches the baseline.")
                    return
                except _StepBack:
                    if has_config_prompt or tty:
                        force_config_prompt = not has_config_prompt
                        step = "config"
                    elif wizard:
                        step = "target"
                    else:
                        raise KeyboardInterrupt
    except (KeyboardInterrupt, EOFError):
        print("Cancelled.", file=sys.stderr)
        raise SystemExit(130) from None
    except (SetupError, OSError, ValueError) as exc:
        print(f"GitHub setup: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
