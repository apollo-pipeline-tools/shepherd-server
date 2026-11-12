"""
Per-role capabilities: extras a Role can grant on top of the tiers.

Names are stable identifiers stored in Role.capabilities, independent of view
and action names. A capability never restricts a supervisor or admin.
"""

CAPABILITIES = {
    "assign_tasks": "Assign users to tasks",
    "manage_team": "Add and remove project team members",
}

# Who holds a capability without listing it in Role.capabilities. Admins hold
# every capability. "supervisor" (the default) means supervisors hold it too;
# "admin" means only admins do, so a supervisor needs the role to list it.
IMPLIED_BY = {
    "manage_team": "admin",
}


def implied_by(name):
    return IMPLIED_BY.get(name, "supervisor")
