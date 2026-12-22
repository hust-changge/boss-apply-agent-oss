"""Recognize BOSS page states without matching words in jobs or messages.

Python sees tab metadata. The same rules run in the page before reading or
writing, with additional checks for a visible challenge or login dialog.
"""
import json
import re


def _title(label):
    brand = r'(?:BOSS直聘|BOSS招聘)'
    divider = r'[-–—_·|:：]*'
    return rf'^(?:{brand}{divider})?(?:{label})(?:{divider}{brand})?$'


# These patterns are shared by Python and JavaScript. Test only the pathname:
# a redirect parameter pointing at a security page is not a challenge itself.
_VERIFY_PATH = r'(?:^/web/(?:user/safe/verify-slider|passport/zp/(?:verify|security))|/security-check)(?:[./_-]|$)'
_LOGIN_PATH = r'^/(?:web/(?:user/|passport/(?:zp/)?)?)?login(?:[./_-]|$)'
_VERIFY_TITLE = _title(r'(?:请完成|请进行)?(?:安全验证|安全校验|访问验证|人机验证|滑块验证|身份验证|行为验证|验证)')
_LOGIN_TITLE = _title(r'(?:请先|账号|用户|扫码|密码)?登录')
_LOADING_TITLE = _title(r'(?:请)?稍候[.。…]*|(?:页面)?加载中[.。…]*')


def verification_path(path):
    return bool(re.search(_VERIFY_PATH, re.split(r'[?#]', path or '', maxsplit=1)[0], re.I))


def status(title='', path=''):
    """Return a page signal, not permission to click. Callers still check the target."""
    title = re.sub(r'\s+', '', title or '')
    if verification_path(path) or re.fullmatch(_VERIFY_TITLE, title, re.I):
        return 'verification'
    if re.search(_LOGIN_PATH, path or '', re.I) or re.fullmatch(_LOGIN_TITLE, title, re.I):
        return 'login'
    if re.fullmatch(_LOADING_TITLE, title, re.I):
        return 'loading'
    return ''


def row_status(row):
    return row.get('guard') or status(row.get('title'), row.get('path'))


# Do not scan body text: the JD, company and chat history can all mention
# verification. A challenge on top of an otherwise valid page takes priority.
STATUS_JS = r"""((verifyPath, verifyTitle, loginPath, loginTitle, loadingTitle) => {
  const matches = (pattern, text) => new RegExp(pattern, 'i').test(text);
  const title = document.title.replace(/\s+/g, '');
  const path = location.pathname;
  const visible = el => {
    if (!el.getClientRects().length || el.closest('[hidden], [aria-hidden="true"]')) return false;
    if (el.checkVisibility) return el.checkVisibility({opacityProperty: true, visibilityProperty: true});
    for (let n = el; n; n = n.parentElement) {
      const style = getComputedStyle(n);
      if (style.visibility !== 'visible' || style.opacity === '0') return false;
    }
    return true;
  };
  const shown = selector => [...document.querySelectorAll(selector)].some(visible);
  if (matches(verifyPath, path) || matches(verifyTitle, title) ||
      shown('.geetest_panel_box, .geetest_slide, .geetest_slider, .geetest_popup_box, ' +
            '.geetest_box, .geetest_panel, .captcha-dialog, .verify-slider, .security-check-dialog, ' +
            'iframe[src*="captcha" i], iframe[src*="geetest" i], iframe[title="安全验证"], ' +
            '[role="dialog"][aria-label="安全验证"]')) return 'verification';
  for (const el of document.querySelectorAll('[role="dialog"], .dialog-wrap, .verify-wrap, .captcha-box')) {
    if (!visible(el)) continue;
    const heading = el.querySelector('h1, h2, h3, [role="heading"], .dialog-title, .title');
    if (heading && visible(heading) && matches(verifyTitle, heading.innerText.replace(/\s+/g, '')))
      return 'verification';
  }
  if (matches(loginPath, path) || matches(loginTitle, title) ||
      shown('.login-dialog, .login-register-dialog, .login-form input[type="password"], ' +
            '[role="dialog"][aria-label="登录"]')) return 'login';
  return matches(loadingTitle, title) ? 'loading' : '';
})""" + '(' + ','.join(json.dumps(p) for p in (
    _VERIFY_PATH, _VERIFY_TITLE, _LOGIN_PATH, _LOGIN_TITLE, _LOADING_TITLE)) + ')'

GUARD_JS = 'const guard = ' + STATUS_JS + '; if (guard) return JSON.stringify({guard});\n'
