from aiogram.filters.callback_data import CallbackData


class DeleteSignedUser(CallbackData, prefix="desu"):
    id: int

class DeleteSignedChat(CallbackData, prefix="desc"):
    id: int

class ToggleGroupRight(CallbackData, prefix="tgright"):
    id: int
    right: str
    on: bool

class BootErrorFile(CallbackData, prefix="booterr"):
    boot: int
    idx: int

class BootModuleDisable(CallbackData, prefix="bootoff"):
    boot: int
    idx: int

class AccessRequest(CallbackData, prefix="accreq"):
    id: int
    do: str

class ModuleCheckAction(CallbackData, prefix="modchk"):
    token: int
    idx: int
    do: str

class RememberChatId(CallbackData, prefix="rech"):
    id: str
    do: str

class RememberDealId(CallbackData, prefix="rede"):
    de_id: str
    do: str


class DeleteIncludedRestoreItem(CallbackData, prefix="delinre"):
    index: int
    h: str = "" # хеш элемента: после сдвига индексов второе нажатие не удалит соседний

class DeleteExcludedRestoreItem(CallbackData, prefix="delexre"):
    index: int
    h: str = ""


class DeleteIncludedCompleteDeal(CallbackData, prefix="delinco"):
    index: int
    h: str = ""

class DeleteExcludedCompleteDeal(CallbackData, prefix="delexco"):
    index: int
    h: str = ""


class DeleteIncludedBumpItem(CallbackData, prefix="delinbu"):
    index: int
    h: str = ""

class DeleteExcludedBumpItem(CallbackData, prefix="delexbu"):
    index: int
    h: str = ""


class EnterFastReplyText(CallbackData, prefix="enrepl"):
    index: int

class DeleteFastReply(CallbackData, prefix="delrepl"):
    index: int
    h: str = ""


class SelectBankCard(CallbackData, prefix="sebaca"):
    id: str

class SelectSbpBank(CallbackData, prefix="sesbp"):
    id: str


class SendLogsFile(CallbackData, prefix="selogs"):
    lines: int


class SetNewDelivPiece(CallbackData, prefix="sepiece"):
    val: bool

class DeleteDelivGood(CallbackData, prefix="delgod"):
    index: int
    h: str = ""


class DeleteDataReplacementValue(CallbackData, prefix="deldrv"):
    index: int
    h: str = ""


class ChangeDealsFilter(CallbackData, prefix="chdf"):
    di: int = -1
    st: int = -1

class ChangeItemsFilter(CallbackData, prefix="chif"):
    st: int = -1
    ga_id: str = ""
    ca_id: str = ""

class ChangeTransactionsFilter(CallbackData, prefix="chtf"):
    st: int = -1
    op: int = -1
    pr: int = -1
    min_val: int = -1
    max_val: int = -1
    from_dt: str = ""
    to_dt: str = ""

class ChangeReviewsFilter(CallbackData, prefix="chrf"):
    st: int = -1
    cr: int = -1
    rt: int = -1
    ga_id: str = ""
    ca_id: str = ""
    min_pr: int = -1
    max_pr: int = -1


class ConfirmPublishItem(CallbackData, prefix="cpit"):
    st_id: str