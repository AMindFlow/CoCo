"""Select the supported built-in protocol for a managed CLI."""
if __package__:
    from . import dsh_headless
else:
    import dsh_headless


TERMINAL_RESOURCE_FAILURES = tuple(dsh_headless.RESOURCE_FAILURES.values())


def match_terminal_protocol(observation, argv):
    return dsh_headless.PROTOCOL_ID if dsh_headless.matches(observation, argv) else None


def terminal_protocol(protocol_id):
    return dsh_headless if protocol_id == dsh_headless.PROTOCOL_ID else None
