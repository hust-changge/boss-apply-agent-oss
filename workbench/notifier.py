"""Optional enterprise WeChat delivery of the workbench's aggregate run counts."""
import json
import urllib.request
from http.client import HTTPException

from . import ai_config
from .greeting_llm import NoRedirect


def notify_summary(config, text):
    """Send only caller-supplied totals. A failed notification never changes the delivery state."""
    try:
        settings = ai_config.resolve(config)
        if not settings['webhook_enabled'] or not settings['webhook_url'] or not text:
            return False
        data = json.dumps({'msgtype': 'text', 'text': {'content': text[:500]}}).encode('utf-8')
        request = urllib.request.Request(settings['webhook_url'], data=data,
                                         headers={'Content-Type': 'application/json'})
        with urllib.request.build_opener(NoRedirect).open(request, timeout=5) as response:
            reply = json.loads(response.read(8192))
            return isinstance(reply, dict) and reply.get('errcode') == 0
    except (ValueError, OSError, HTTPException, RecursionError):
        return False
