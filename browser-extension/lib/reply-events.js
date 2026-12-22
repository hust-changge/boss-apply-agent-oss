// 仅通知后台会话有变化。消息内容、联系人和页面地址不随通知发送。
(() => {
  const onChat = () => /^\/web\/geek\/chat(?:\/|$)/.test(location.pathname);
  if (!onChat() || globalThis.__bossReplyEvents) return;
  globalThis.__bossReplyEvents = true;
  const initialLoad = !globalThis.__bossReplyScan;
  const scope = '.chat-record, .message-list, .chat-message-list, .chat-message .im-list, .message-item, ' +
    '.chat-header, .chat-head, .chat-title, .chat-user-info, .chat-top';
  let timer;
  function changed() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!onChat() || !chrome.runtime?.id) return stop();
      chrome.runtime.sendMessage({ type: 'conversationChanged' }).catch(stop);
    }, 650);
  }
  const observer = new MutationObserver(records => {
    if (!onChat() || !chrome.runtime?.id) return stop();
    for (const mutation of records) {
      const target = mutation.target;
      const el = target.nodeType === Node.ELEMENT_NODE ? target : target.parentElement;
      if (el?.closest('.user-list, .chat-sidebar, .contacts-list, .chat-input, [contenteditable="true"]')) continue;
      if (el?.closest(scope) || [...mutation.addedNodes].some(n => n.matches?.(scope) || n.querySelector?.(scope))) {
        changed();
        return;
      }
    }
  });
  function stop() {
    clearTimeout(timer);
    observer.disconnect();
    if (chrome.runtime?.id) chrome.storage.onChanged.removeListener(onSettings);
    delete globalThis.__bossReplyEvents;
  }
  function onSettings(changes, area) {
    if (area === 'local' && changes.autoReplies && !changes.autoReplies.newValue) stop();
  }
  chrome.storage.onChanged.addListener(onSettings);
  chrome.storage.local.get('autoReplies').then(({ autoReplies }) => {
    if (autoReplies !== true || !globalThis.__bossReplyEvents) return stop();
    observer.observe(document, { childList: true, subtree: true, characterData: true });
    if (initialLoad) changed();
  }).catch(stop);
})();
