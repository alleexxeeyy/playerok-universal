from settings import Settings as main_sett


def has_access(event) -> bool:
    return getattr(event.from_user, "id", None) in main_sett.get("config")["telegram"]["bot"]["signed_users"]
