import requests


class BotCheckDetectedException(Exception):
    """
    Ошибка обнаружения проверки на бота при отправке запроса.

    :param response: Объект ответа.
    :type response: `requests.Response`
    """
    
    def __str__(self):
        msg = (
            "Бот-проверка заметила подозрительную активность при отправке запроса на сайт Playerok. "
            "Чтобы продолжить работу, войдите по API-ключу или поменяйте cookies на актуальные."
        )
        return msg


class RequestFailedError(Exception):
    """
    Исключение, которое возбуждается, если код ответа не равен 200.

    :param response: Объект ответа.
    :type response: `requests.Response`
    """

    def __init__(self, response: requests.Response):
        self.response = response
        self.status_code = self.response.status_code
        self.html_text = self.response.text

    def __str__(self):
        msg = (
            f"Ошибка запроса к {self.response.url}"
            f"\nКод ошибки: {self.status_code}"
            f"\nОтвет: {self.html_text}"
        )
        return msg


class RequestPlayerokError(Exception):
    """
    Исключение, которое возбуждается, если возникла ошибка запроса на стороне Playerok.

    :param response: Объект ответа.
    :type response: `requests.Response`
    """

    def __init__(self, response: requests.Response):
        self.response = response
        self.json = response.json()
        self.error_code = self.json["errors"][0]["extensions"]["code"]
        self.error_message = self.json["errors"][0]["message"]

    def __str__(self):
        msg = (
            f"Ошибка запроса к {self.response.url}"
            f"\nКод ошибки: {self.error_code}"
            f"\nСообщение: {self.error_message}"
        )
        return self.error_message or msg


class RequestSendingError(Exception):
    """
    Исключение, которое возбуждается, если не удалось отправить запрос за несколько попыток.

    :param url: URL запроса.
    :type url: `str`

    :param error: Текст ошибки.
    :type error: `str`

    :param maybe_sent: Запрос мог дойти до Playerok (например, ответ не пришёл за отведённое время).
        Мутацию в таком случае повторно не отправляют, чтобы она не выполнилась дважды.
    :type maybe_sent: `bool`
    """

    def __init__(self, url: str, error: str, maybe_sent: bool = False):
        self.url = url
        self.error = error
        self.maybe_sent = maybe_sent

    def __str__(self):
        msg = (
            f"Ошибка при попытке отправить запрос к {self.url}"
            f"\nТекст ошибки: {self.error}"
        )
        return msg


class UnauthorizedError(Exception):
    """Исключение, которое возбуждается, если не удалось авторизоваться в аккаунте Playerok."""

    def __str__(self):
        return "Не удалось подключиться к аккаунту Playerok. Проверьте API-ключ: он мог истечь, или его отозвали (при входе по кукам — token или cookies)."


class NotInitiatedError(Exception):
    """Исключение, которое возбуждается, если аккаунт Playerok не был инициализирован (не был вызван метод `get()`)."""

    def __str__(self):
        return (
            "Аккаунт Playerok не инициализирован для выполнения этого действия. "
            "Прежде чем сделать это, вызовите метод Account(...).get()."
        )
