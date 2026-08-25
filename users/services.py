from users.models import User, Role, JWTToken


def revoke_all_sessions(user):
    """
    Revoke every active JWTToken for a user. Used by deactivate() and
    set_password() today; reusable anywhere else a security-sensitive
    change needs to force re-authentication without duplicating the query.
    """
    user.deactivate()
    JWTToken.objects.filter(user=user, is_active=True).update(is_active=False)


def create_user_account(*, username, email, password=None, departments=None, **fields):
    user = User.objects.create_user(
        username=username, email=email, password=password, **fields
    )
    if departments:
        user.departments.set(departments)
    return user
