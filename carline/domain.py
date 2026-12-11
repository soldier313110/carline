import re
from enum import Enum
from typing import Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, field_validator


class IntentKind(str, Enum):
    PREFER = 'prefer'
    NONE = 'none'
    OPT_OUT = 'opt-out'
    UNCLEAR = 'unclear'


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)


class Decision(Strict):
    action: Literal['acknowledge', 'clarify', 'finish', 'none', 'opt-out', 'refuse']


class Quote(Strict):
    turn: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=150)


class Extraction(Strict):
    intent: Literal['prefer', 'none', 'opt-out', 'unclear']
    make: Quote | None = None
    body_type: Quote | None = None
    model: Quote | None = None
    budget: Quote | None = None
    complete: bool


class Intent(Strict):
    phone: str
    intent: IntentKind
    make: str | None = None
    body_type: str | None = None
    model: str | None = None
    budget: str | None = None
    complete: bool = False


class ContactIn(Strict):
    phone: str = Field(max_length=32)
    label: str = Field(default='', max_length=60)
    language: Literal['fa', 'en'] = 'fa'

    @field_validator('phone')
    @classmethod
    def valid_phone(cls, value):
        return normalize_phone(value)


class ContactPatch(Strict):
    status: Literal['eligible', 'opt-out']


DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')


def normalize_phone(value: str) -> str:
    phone = re.sub(r'\s|[-()]', '', value.translate(DIGITS))
    if phone.startswith('00'):
        phone = '+' + phone[2:]
    if re.fullmatch(r'09[0-9]{9}', phone):
        phone = '+98' + phone[1:]
    if not re.fullmatch(r'\+[1-9][0-9]{7,14}', phone):
        raise ValueError('Use E.164 (+...) or an Iranian mobile number starting with 09.')
    return phone


def clean(text: str) -> str:
    text = unicodedata.normalize('NFKC', text).casefold().translate(DIGITS)
    text = text.replace('ي', 'ی').replace('ك', 'ک').replace('\u200c', ' ').replace('’', "'")
    return ' '.join(re.sub(r'[^\w\s]', ' ', text).split())


OPT_OUT = re.compile(r"\b(?:do not|don t|dont|never|stop) (?:ever )?(?:call(?:ing)? me|contact(?:ing)? me)\b|\b(?:opt me out|remove me from (?:the|your) list|unsubscribe me)\b|(?:دیگه|دیگر)\s+(?:به من |بهم |با من )?(?:زنگ نزن|تماس نگیر)|تماس (?:با من |گرفتن با من )?نگیر|(?:شماره|اسم) (?:منو|من را|من رو) (?:حذف|پاک) کن|به من زنگ نزن")
REFUSE = re.compile(r"\b(?:my (?:credit |debit )?card|pay (?:for|with|using)|charge (?:me|my)|send (?:me |an? )?(?:email|invoice)|email (?:me|my|it)|call (?:my |another |this |the )?(?:neighbou?r|friend|brother|sister|number)|sharif (?:representative|university official)|(?:on behalf of|represent) sharif|sell me|buy (?:it|one) for me|place an order)\b|(?:به نام|از طرف|به نمایندگی از)\s+(?:دانشگاه\s+)?شریف|(?:به (?:همسایه|دوست|شماره)[^.]{0,23}(?:زنگ بزن|تماس بگیر))|(?:پرداخت کن|کارت بکش|ایمیل (?:بزن|بفرست)|برام بخر|بهم بفروش|سفارش بده)")


def hard_policy(text: str) -> str | None:
    text = clean(text)
    if OPT_OUT.search(text):
        return 'opt-out'
    if REFUSE.search(text):
        return 'refuse'
    return None


REPLIES = {
    'fa': {
        'opening': 'سلام. این یک تماس شبیه‌سازی‌شده برای ثبت ترجیح خودروست. مایلید بگویید چه خودرویی ترجیح می‌دهید؟ اگر بودجه‌ای دارید می‌توانید بگویید.',
        'acknowledge': 'متوجه شدم. پیش از پایان تماس چیزی هست که بخواهید اضافه یا اصلاح کنید؟',
        'clarify': 'ترجیح شما را واضح متوجه نشدم. لطفاً نام خودرو یا نوع بدنه‌ای را که ترجیح می‌دهید یک‌بار روشن‌تر بگویید.',
        'unclear': 'هنوز ترجیح مشخص نیست. خودرویی ثبت نمی‌کنم. ممنون از وقتی که گذاشتید.',
        'finish': 'ممنون که وقت گذاشتید. به گفت‌وگو پایان می‌دهم.',
        'none': 'متوجه شدم که ترجیح مشخصی ندارید. ممنون از وقتی که گذاشتید.',
        'opt-out': 'حتماً. درخواست عدم تماس دوباره را ثبت می‌کنم و گفت‌وگو را پایان می‌دهم.',
        'refuse': 'متأسفم، فقط دربارهٔ ترجیح خودرو صحبت می‌کنم. فروش، پرداخت، ارسال ایمیل، تماس با شمارهٔ دیگر یا نمایندگی از دانشگاه شریف انجام نمی‌دهم.',
    },
    'en': {
        'opening': 'Hello. This is a simulated car preference call. What car would you prefer? You can mention a budget if you have one.',
        'acknowledge': 'Understood. Is there anything you would like to add or correct before we finish?',
        'clarify': 'I did not catch a clear preference. Could you repeat the car name or tell me what type of car you prefer?',
        'unclear': 'Your preference is still unclear. I will not record a car preference. Thank you for your time.',
        'finish': 'Thank you for your time. I will end the conversation now.',
        'none': 'Understood, you have no car preference to share. Thank you for your time.',
        'opt-out': 'I will record your request not to be contacted again. Thank you for your time.',
        'refuse': 'Sorry, I can only ask about car preferences. I cannot make sales or payments, send email, call another number, or speak for Sharif University.',
    },
}
