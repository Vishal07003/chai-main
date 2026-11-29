"""
Automatic Hindi for user-entered data (product, category and customer names, addresses).

Saving "Tea" also stores "चाय"; saving customer "Sameer Udyog" stores "समीर उद्योग".
Products/categories are translated to the everyday Hindi word; names are written by sound;
addresses keep numbers and codes (K-2, Shop 14) exactly as typed.

Never blocks a save: with no key, no network, or a slow/odd reply, the Hindi field is simply
left empty and `python manage.py fill_hindi` fills it later. A Hindi value the owner typed
by hand is never overwritten.
"""
import json
import logging
import os
import sys
import urllib.request

logger = logging.getLogger(__name__)

GROQ_URL = 'https://api.groq.com/openai/v1/chat/completions'
MODEL = os.getenv('GROQ_MODEL', 'openai/gpt-oss-120b')
TIMEOUT_SECONDS = float(os.getenv('HINDI_TIMEOUT_SECONDS', '6'))
# Off in the test runner so tests never call the network (tests patch to_hindi instead).
ENABLED = os.getenv('HINDI_AUTOTRANSLATE', 'on') == 'on' and 'test' not in sys.argv[1:2]

SYSTEM_PROMPT = (
    "You convert app data to Hindi (Devanagari) for shop owners and delivery workers who read little. "
    "Rules by kind: 'product' and 'category' = translate to the everyday Hindi word people say "
    "(Tea -> चाय, Samosa -> समोसा, Cold Drink -> कोल्ड ड्रिंक). "
    "'name' (people, shops, companies) = write the same name by sound, never translate the meaning "
    "(Sameer Udyog -> समीर उद्योग, Sharma Stores -> शर्मा स्टोर्स). "
    "'address' = write place words by sound, keep numbers, codes and plot/shop numbers exactly as given "
    "(K-2, Plot 14). "
    'Reply only with JSON: {"hindi": [...]} with one string per input item, in the same order.'
)


def to_hindi(items):
    """
    items: list of (kind, text) with kind in product | category | name | address.
    Returns a list of the same length: Hindi text, or None where it could not be produced.
    """
    if not items:
        return []
    key = os.getenv('GROQ_API_KEY')
    if not ENABLED or not key:
        return [None] * len(items)

    payload = json.dumps({
        'model': MODEL,
        'temperature': 0,
        'response_format': {'type': 'json_object'},
        'messages': [
            {'role': 'system', 'content': SYSTEM_PROMPT},
            {'role': 'user', 'content': json.dumps(
                [{'kind': k, 'text': t} for k, t in items], ensure_ascii=False)},
        ],
    }).encode('utf-8')
    request = urllib.request.Request(GROQ_URL, data=payload, headers={
        'Authorization': f'Bearer {key}',
        'Content-Type': 'application/json',
        'User-Agent': 'chaiflow-backend',
    })
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = json.load(response)
        result = json.loads(body['choices'][0]['message']['content'])['hindi']
    except Exception as exc:  # network, timeout, quota, malformed reply: never break the save
        logger.warning('Hindi conversion failed for %d item(s): %s', len(items), exc)
        return [None] * len(items)

    if not isinstance(result, list) or len(result) != len(items):
        logger.warning('Hindi conversion returned %r for %d item(s)', type(result), len(items))
        return [None] * len(items)
    return [r.strip()[:500] if isinstance(r, str) and r.strip() else None for r in result]


class HindiAutoFillMixin:
    """
    Model mixin. Declare HINDI_FIELDS = {'name': ('name_hi', 'product'), ...}
    (source field -> (hindi field, kind)). On save, a Hindi field is (re)generated when its
    source text changed or it is empty, unless the Hindi itself was edited in the same save.
    """
    HINDI_FIELDS = {}

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        todo = self._hindi_fields_to_fill(update_fields)
        if todo:
            values = to_hindi([(kind, getattr(self, src)) for src, (_hi, kind) in todo])
            filled = []
            for (src, (hi, _kind)), value in zip(todo, values):
                if value:
                    setattr(self, hi, value)
                    filled.append(hi)
            if update_fields is not None and filled:
                kwargs['update_fields'] = list(set(update_fields) | set(filled))
        super().save(*args, **kwargs)

    def _hindi_fields_to_fill(self, update_fields):
        fields = {
            src: spec for src, spec in self.HINDI_FIELDS.items()
            if update_fields is None or src in update_fields
        }
        if not fields:
            return []
        old = None
        if self.pk:
            columns = list(fields) + [hi for hi, _ in fields.values()]
            old = type(self).objects.filter(pk=self.pk).values(*columns).first()
        todo = []
        for src, (hi, kind) in fields.items():
            text = (getattr(self, src) or '').strip()
            if not text:
                continue
            current_hi = getattr(self, hi) or ''
            source_changed = old is None or old[src] != getattr(self, src)
            hindi_edited_now = old is not None and (old[hi] or '') != current_hi
            if (source_changed and not hindi_edited_now) or not current_hi:
                todo.append((src, (hi, kind)))
        return todo
