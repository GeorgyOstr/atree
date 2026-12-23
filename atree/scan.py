"""Collect talks from every adapter."""
from .agents import AGENTS
from .agents.base import prune_caches


def scan_all(errors=None, spent=None, running=None):
    """Every adapter's talks; ``spent`` (a dict), when given, gets {agent: tokens per local day}
    of the talks they don't list (another account's); ``running`` gets {agent: (agents, subagents)
    running now}, those accounts' included."""
    talks = []
    for agent in AGENTS:
        try:
            found = agent.scan()
            talks.extend(found)
            if running is not None:
                running[agent.name] = agent.running(found)
            days = agent.unlisted_tdays() if spent is not None else None
            if days:
                spent[agent.name] = days
        except Exception as e:  # one broken adapter must not hide the others
            msg = "scanning %s failed: %s" % (agent.label, e)
            if errors is None:
                print("atree: " + msg)
            else:
                errors.append(msg)
    prune_caches()
    return talks
