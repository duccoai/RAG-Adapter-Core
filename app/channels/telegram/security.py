import hmac


TELEGRAM_SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def verify_telegram_secret(
    provided_secret: str | None,
    expected_secret: str | None,
) -> bool:
    if not provided_secret or not expected_secret:
        return False

    return hmac.compare_digest(
        provided_secret.encode("utf-8"),
        expected_secret.encode("utf-8"),
    )