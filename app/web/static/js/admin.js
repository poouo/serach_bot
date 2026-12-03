/* =============================================================================
   TG Search admin panel — shared UI behaviour.
   Vanilla JS, no dependencies. Handles CSRF-aware fetch, toasts, modals,
   delegated data-action handlers, theme switching, mobile sidebar, dashboard
   chart + 15s polling, and form submissions.
   ============================================================================= */
(function () {
  'use strict';

  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = csrfMeta ? csrfMeta.getAttribute('content') || '' : '';
  var modalRoot = document.getElementById('modal-root');
  var toastRoot = document.getElementById('toast-root');
  var dynamicClose = null;

  /* ------------------------------------------------------------- helpers */
  function $(selector, root) {
    return (root || document).querySelector(selector);
  }

  function $$(selector, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(selector));
  }

  function escapeHtml(value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatCount(value) {
    var num = Number(value);
    if (!isFinite(num)) return String(value);
    if (Math.abs(num) >= 1000000000) return trimZero(num / 1000000000) + 'B';
    if (Math.abs(num) >= 1000000) return trimZero(num / 1000000) + 'M';
    if (Math.abs(num) >= 1000) return trimZero(num / 1000) + 'K';
    return String(Math.round(num));
  }

  function trimZero(value) {
    var text = value.toFixed(1);
    return text.replace(/\.0$/, '');
  }

  function formatBytes(value) {
    var num = Number(value);
    if (!isFinite(num) || num <= 0) return '0 B';
    var units = ['B', 'KB', 'MB', 'GB', 'TB'];
    var index = 0;
    while (num >= 1024 && index < units.length - 1) {
      num /= 1024;
      index += 1;
    }
    var fixed = index === 0 ? String(Math.round(num)) : num.toFixed(1).replace(/\.0$/, '');
    return fixed + ' ' + units[index];
  }

  function setBusy(element, busy) {
    if (!element) return;
    if (busy) {
      element.setAttribute('data-busy', 'true');
      if ('disabled' in element) element.disabled = true;
    } else {
      element.removeAttribute('data-busy');
      if ('disabled' in element) element.disabled = false;
    }
  }

  /* ---------------------------------------------------------------- toast */
  function toast(message, type, timeout) {
    if (!toastRoot) return;
    var kind = type || 'info';
    var node = document.createElement('div');
    node.className = 'toast toast--' + kind;
    node.setAttribute('role', 'status');
    var text = document.createElement('span');
    text.textContent = String(message === null || message === undefined ? '' : message);
    node.appendChild(text);
    toastRoot.appendChild(node);
    var life = typeof timeout === 'number' ? timeout : 4200;
    var timer = window.setTimeout(function () {
      node.classList.add('is-leaving');
      window.setTimeout(function () {
        if (node.parentNode) node.parentNode.removeChild(node);
      }, 200);
    }, life);
    node.addEventListener('click', function () {
      window.clearTimeout(timer);
      if (node.parentNode) node.parentNode.removeChild(node);
    });
    while (toastRoot.children.length > 4) {
      toastRoot.removeChild(toastRoot.firstElementChild);
    }
  }

  /* ----------------------------------------------------------- JSON fetch */
  function api(path, options) {
    var opts = options || {};
    var method = (opts.method || 'GET').toUpperCase();
    var headers = { Accept: 'application/json' };
    if (opts.headers) {
      Object.keys(opts.headers).forEach(function (key) {
        headers[key] = opts.headers[key];
      });
    }
    if (method !== 'GET' && method !== 'HEAD') {
      headers['X-CSRF-Token'] = csrfToken;
    }
    var request = {
      method: method,
      headers: headers,
      credentials: 'same-origin'
    };
    if (opts.body !== undefined && opts.body !== null) {
      headers['Content-Type'] = 'application/json';
      request.body = JSON.stringify(opts.body);
    }
    return fetch(path, request).then(
      function (response) {
        if (response.status === 401) {
          var next = encodeURIComponent(window.location.pathname + window.location.search);
          window.location.href = '/login?next=' + next;
          throw new Error('登录已过期，请重新登录');
        }
        var contentType = response.headers.get('content-type') || '';
        var isJson = contentType.indexOf('application/json') !== -1;
        return (isJson ? response.json().catch(function () { return null; }) : response.text().catch(function () { return ''; })).then(function (payload) {
          if (!response.ok) {
            var detail = '';
            if (payload && typeof payload === 'object') {
              detail = payload.detail || payload.error || payload.message || '';
              if (Array.isArray(detail)) {
                detail = detail.map(function (item) {
                  if (item && typeof item === 'object') return item.msg || item.message || JSON.stringify(item);
                  return String(item);
                }).join('；');
              }
            } else if (typeof payload === 'string') {
              detail = payload.slice(0, 240);
            }
            var error = new Error(detail || ('请求失败（HTTP ' + response.status + '）'));
            error.status = response.status;
            error.payload = payload;
            throw error;
          }
          return payload;
        });
      },
      function () {
        throw new Error('网络请求失败，请检查连接后重试');
      }
    );
  }

  /* Multipart/urlencoded form POST (used by endpoints that read request.form()). */
  function apiForm(path, form) {
    return fetch(path, {
      method: 'POST',
      headers: { Accept: 'application/json', 'X-CSRF-Token': csrfToken },
      body: new FormData(form),
      credentials: 'same-origin'
    }).then(
      function (response) {
        if (response.status === 401) {
          var next = encodeURIComponent(window.location.pathname + window.location.search);
          window.location.href = '/login?next=' + next;
          throw new Error('登录已过期，请重新登录');
        }
        return response.json().catch(function () { return null; }).then(function (payload) {
          if (!response.ok) {
            var detail = '';
            if (payload && typeof payload === 'object') {
              detail = payload.detail || payload.error || payload.message || '';
              if (Array.isArray(detail)) {
                detail = detail.map(function (item) {
                  if (item && typeof item === 'object') return item.msg || item.message || JSON.stringify(item);
                  return String(item);
                }).join('；');
              }
            }
            throw new Error(detail || ('请求失败（HTTP ' + response.status + '）'));
          }
          return payload;
        });
      },
      function () {
        throw new Error('网络请求失败，请检查连接后重试');
      }
    );
  }

  /* --------------------------------------------------------------- modals */
  function visibleLayers() {
    return $$('.modal-layer').filter(function (layer) {
      return !layer.hasAttribute('hidden') && layer.offsetParent !== null;
    });
  }

  function lockScroll(locked) {
    if (locked) {
      document.body.classList.add('modal-open');
      document.body.style.overflow = 'hidden';
    } else if (visibleLayers().length === 0) {
      document.body.classList.remove('modal-open');
      document.body.style.overflow = '';
    }
  }

  function focusFirst(layer) {
    var target = layer.querySelector('[autofocus]') ||
      layer.querySelector('input:not([type="hidden"]):not([disabled]), select, textarea, button:not([disabled])');
    if (target) {
      window.setTimeout(function () { target.focus({ preventScroll: true }); }, 30);
    }
  }

  function openModal(name) {
    var layer = document.querySelector('.modal-layer[data-modal="' + name + '"]');
    if (!layer) return;
    layer.removeAttribute('hidden');
    lockScroll(true);
    focusFirst(layer);
    layer.setAttribute('data-open', 'true');
    document.dispatchEvent(new CustomEvent('modal:open', { detail: { name: name } }));
  }

  function closeLayer(layer) {
    if (!layer) return;
    layer.setAttribute('hidden', '');
    layer.removeAttribute('data-open');
    if (layer === modalRoot) {
      modalRoot.textContent = '';
    }
    lockScroll(false);
    if (typeof window.__afterModalClose === 'function') {
      var callback = window.__afterModalClose;
      window.__afterModalClose = null;
      callback();
    }
  }

  function closeModalByName(name) {
    var layer = document.querySelector('.modal-layer[data-modal="' + name + '"]');
    if (layer) closeLayer(layer);
  }

  function trapFocus(event) {
    if (event.key !== 'Tab') return;
    var layers = visibleLayers();
    if (!layers.length) return;
    var layer = layers[layers.length - 1];
    var focusables = $$('a[href], button:not([disabled]), input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])', layer)
      .filter(function (el) { return el.offsetParent !== null; });
    if (!focusables.length) return;
    var first = focusables[0];
    var last = focusables[focusables.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function confirmDialog(options) {
    var config = options || {};
    if (!modalRoot) return Promise.resolve(false);
    return new Promise(function (resolve) {
      var priorFocus = document.activeElement;
      var done = false;

      var header = document.createElement('div');
      header.className = 'modal__header';
      var icon = document.createElement('span');
      icon.className = 'modal__icon' + (config.danger ? ' modal__icon--danger' : '');
      icon.innerHTML = config.danger
        ? '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>'
        : '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>';
      var titles = document.createElement('div');
      titles.className = 'modal__titles';
      var title = document.createElement('p');
      title.className = 'modal__title';
      title.textContent = config.title || '确认操作';
      titles.appendChild(title);
      header.appendChild(icon);
      header.appendChild(titles);

      var body = document.createElement('div');
      body.className = 'modal__body';
      var message = document.createElement('p');
      message.className = 'text-sm text-muted';
      message.textContent = config.message || '确定要执行此操作吗？';
      body.appendChild(message);

      var footer = document.createElement('div');
      footer.className = 'modal__footer';
      var cancel = document.createElement('button');
      cancel.type = 'button';
      cancel.className = 'btn btn--secondary btn--sm';
      cancel.textContent = config.cancelText || '取消';
      var accept = document.createElement('button');
      accept.type = 'button';
      accept.className = 'btn btn--sm ' + (config.danger ? 'btn--danger' : 'btn--primary');
      accept.textContent = config.confirmText || '确认';
      footer.appendChild(cancel);
      footer.appendChild(accept);

      var modal = document.createElement('div');
      modal.className = 'modal modal--sm';
      modal.setAttribute('role', 'alertdialog');
      modal.setAttribute('aria-modal', 'true');
      modal.appendChild(header);
      modal.appendChild(body);
      modal.appendChild(footer);

      function finish(result) {
        if (done) return;
        done = true;
        dynamicClose = null;
        modalRoot.setAttribute('hidden', '');
        modalRoot.textContent = '';
        document.body.classList.remove('modal-open');
        document.body.style.overflow = '';
        if (priorFocus && priorFocus.focus) {
          window.setTimeout(function () { priorFocus.focus({ preventScroll: true }); }, 20);
        }
        resolve(result);
      }

      cancel.addEventListener('click', function () { finish(false); });
      accept.addEventListener('click', function () { finish(true); });
      modalRoot.addEventListener('click', function (event) {
        if (event.target === modalRoot) finish(false);
      });
      dynamicClose = function () { finish(false); };

      modalRoot.textContent = '';
      modalRoot.appendChild(modal);
      modalRoot.removeAttribute('hidden');
      document.body.classList.add('modal-open');
      document.body.style.overflow = 'hidden';
      window.setTimeout(function () { accept.focus({ preventScroll: true }); }, 30);
    });
  }

  function copyText(value) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(value);
    }
    return new Promise(function (resolve, reject) {
      try {
        var area = document.createElement('textarea');
        area.value = value;
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        document.execCommand('copy');
        document.body.removeChild(area);
        resolve();
      } catch (error) {
        reject(error);
      }
    });
  }

  function showTokenModal(token) {
    if (!modalRoot) return;
    var header = document.createElement('div');
    header.className = 'modal__header';
    var icon = document.createElement('span');
    icon.className = 'modal__icon';
    icon.innerHTML = '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="7.5" cy="15.5" r="4.5"/><path d="m10.7 12.3 8.8-8.8"/><path d="m16 7 3 3"/><path d="m18 5 2 2"/></svg>';
    var titles = document.createElement('div');
    titles.className = 'modal__titles';
    var title = document.createElement('p');
    title.className = 'modal__title';
    title.textContent = 'API 令牌已创建';
    var desc = document.createElement('p');
    desc.className = 'modal__desc';
    desc.textContent = '此令牌只会显示这一次，请立即复制并妥善保存。关闭后无法再次查看。';
    titles.appendChild(title);
    titles.appendChild(desc);
    header.appendChild(icon);
    header.appendChild(titles);

    var body = document.createElement('div');
    body.className = 'modal__body';
    var once = document.createElement('div');
    once.className = 'token-once';
    once.textContent = token;
    var actions = document.createElement('div');
    actions.className = 'row mt-2';
    var copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'btn btn--primary btn--sm';
    copy.textContent = '复制令牌';
    copy.addEventListener('click', function () {
      copyText(token).then(function () { toast('令牌已复制到剪贴板', 'success'); }, function () { toast('复制失败，请手动选择复制', 'error'); });
    });
    actions.appendChild(copy);
    body.appendChild(once);
    body.appendChild(actions);

    var footer = document.createElement('div');
    footer.className = 'modal__footer';
    var close = document.createElement('button');
    close.type = 'button';
    close.className = 'btn btn--secondary btn--sm';
    close.textContent = '我已保存，关闭';
    footer.appendChild(close);

    var modal = document.createElement('div');
    modal.className = 'modal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.appendChild(header);
    modal.appendChild(body);
    modal.appendChild(footer);

    function finish() {
      dynamicClose = null;
      modalRoot.setAttribute('hidden', '');
      modalRoot.textContent = '';
      document.body.classList.remove('modal-open');
      document.body.style.overflow = '';
      var callback = window.__afterModalClose;
      window.__afterModalClose = null;
      if (typeof callback === 'function') callback();
    }
    close.addEventListener('click', finish);
    dynamicClose = finish;
    modalRoot.textContent = '';
    modalRoot.appendChild(modal);
    modalRoot.removeAttribute('hidden');
    document.body.classList.add('modal-open');
    document.body.style.overflow = 'hidden';
    window.setTimeout(function () { copy.focus({ preventScroll: true }); }, 30);
  }

  /* --------------------------------------------------------------- theme */
  function currentTheme() {
    return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme === 'dark' ? 'dark' : 'light');
    try {
      window.localStorage.setItem('tgsearch-theme', theme === 'dark' ? 'dark' : 'light');
    } catch (error) { /* storage may be disabled */ }
    document.dispatchEvent(new CustomEvent('themechange', { detail: { theme: theme } }));
  }

  function toggleTheme() {
    applyTheme(currentTheme() === 'dark' ? 'light' : 'dark');
  }

  /* ------------------------------------------------------------- sidebar */
  function setSidebar(open) {
    document.body.classList.toggle('sidebar-open', !!open);
    $$('[data-action="sidebar-toggle"]').forEach(function (button) {
      button.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
  }

  function setSidebarCollapsed(collapsed) {
    document.documentElement.classList.toggle('sidebar-collapsed', !!collapsed);
    try {
      window.localStorage.setItem('tgsearch-sidebar-collapsed', collapsed ? '1' : '0');
    } catch (err) { /* storage may be disabled */ }
    updateSidebarCollapseButton();
  }

  function updateSidebarCollapseButton() {
    var button = $('[data-action="sidebar-collapse"]');
    if (!button) return;
    var collapsed = document.documentElement.classList.contains('sidebar-collapsed');
    var label = collapsed ? '展开侧栏' : '收起侧栏';
    button.setAttribute('aria-label', label);
    button.setAttribute('title', label);
    button.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  }

  function initSidebarLabels() {
    $$('.sidebar__nav .nav-item').forEach(function (item) {
      var label = item.querySelector('span');
      if (!label) return;
      var text = label.textContent.trim();
      item.setAttribute('title', text);
      item.setAttribute('aria-label', text);
    });
  }

  /* --------------------------------------------------------------- menus */
  function closeMenus(except) {
    $$('[data-menu]').forEach(function (menu) {
      if (menu !== except) {
        menu.setAttribute('hidden', '');
        var trigger = document.querySelector('[data-menu-toggle="' + menu.getAttribute('data-menu') + '"]');
        if (trigger) trigger.setAttribute('aria-expanded', 'false');
      }
    });
  }

  function toggleMenu(name) {
    var menu = document.querySelector('[data-menu="' + name + '"]');
    if (!menu) return;
    var willOpen = menu.hasAttribute('hidden');
    closeMenus(willOpen ? menu : null);
    if (willOpen) menu.removeAttribute('hidden');
    else menu.setAttribute('hidden', '');
    var trigger = document.querySelector('[data-menu-toggle="' + name + '"]');
    if (trigger) trigger.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
  }

  /* --------------------------------------------------------- form helpers */
  function collectFormPayload(form) {
    var payload = {};
    Array.prototype.forEach.call(form.elements, function (el) {
      if (!el.name || el.disabled) return;
      var name = el.name;
      var type = el.getAttribute('data-type') || '';
      if (el.type === 'checkbox') {
        if (type === 'bool' || el.hasAttribute('data-bool')) {
          payload[name] = el.checked;
        } else if (el.checked) {
          if (!Array.isArray(payload[name])) payload[name] = [];
          payload[name].push(el.value);
        }
        return;
      }
      if (el.type === 'radio') {
        if (el.checked) payload[name] = el.value;
        return;
      }
      if (el.type === 'file' || el.type === 'submit' || el.type === 'button' || el.type === 'reset') return;
      var value = el.value;
      var split = el.getAttribute('data-split');
      if (split === 'lines' || split === 'csv') {
        var parts = value.split(split === 'lines' ? /\r?\n/ : ',');
        payload[name] = parts.map(function (item) { return item.trim(); }).filter(function (item) { return item.length > 0; });
        return;
      }
      if (type === 'int' || el.type === 'number') {
        var parsed = parseInt(value, 10);
        if (value !== '' && !isNaN(parsed)) payload[name] = parsed;
        return;
      }
      payload[name] = value;
    });
    return payload;
  }

  function handleApiForm(form, event) {
    event.preventDefault();
    var endpoint = form.getAttribute('data-endpoint');
    if (!endpoint) return;
    var submit = form.querySelector('[type="submit"]');
    var payload = collectFormPayload(form);
    var method = (form.getAttribute('data-method') || 'POST').toUpperCase();
    setBusy(submit, true);
    var request;
    if (form.hasAttribute('data-formdata')) {
      request = apiForm(endpoint, form);
    } else {
      request = api(endpoint, { method: method, body: payload });
    }
    request.then(function (result) {
      toast(form.getAttribute('data-success') || '操作成功', 'success');
      var tokenShown = false;
      if (form.getAttribute('data-token-result') === 'true' && result) {
        var token = result.token || (result.data && result.data.token) || '';
        if (token) {
          tokenShown = true;
          /* Reload only after the one-time token modal is dismissed, so the token stays visible. */
          window.__afterModalClose = function () { window.location.reload(); };
          showTokenModal(token);
        }
      }
      var layer = form.closest('.modal-layer');
      if (layer) closeLayer(layer);
      if (form.getAttribute('data-reset') !== 'false') {
        try { form.reset(); } catch (error) { /* noop */ }
      }
      var redirect = form.getAttribute('data-redirect');
      if (redirect) {
        window.location.href = redirect;
      } else if (!tokenShown && form.getAttribute('data-reload') !== 'false') {
        window.setTimeout(function () { window.location.reload(); }, 550);
      }
      return result;
    }).catch(function (error) {
      toast(error.message || '操作失败', 'error');
    }).then(function () {
      setBusy(submit, false);
    });
  }

  function handleSettingsForm(form, event) {
    event.preventDefault();
    var submit = form.querySelector('[type="submit"]');
    var values = {};
    $$('[data-setting]', form).forEach(function (el) {
      var key = el.getAttribute('data-setting');
      var type = el.getAttribute('data-type') || 'text';
      if (type === 'bool') {
        values[key] = !!el.checked;
      } else if (type === 'int') {
        var parsed = parseInt(el.value, 10);
        values[key] = isNaN(parsed) ? 0 : parsed;
      } else {
        values[key] = el.value;
      }
    });
    setBusy(submit, true);
    api('/api/admin/settings', { method: 'POST', body: { values: values } }).then(function () {
      toast('运行时设置已保存', 'success');
      window.setTimeout(function () { window.location.reload(); }, 650);
    }).catch(function (error) {
      toast(error.message || '保存失败', 'error');
    }).then(function () {
      setBusy(submit, false);
    });
  }

  /* ------------------------------------------------------- action helpers */
  function reloadSoon(delay) {
    window.setTimeout(function () { window.location.reload(); }, typeof delay === 'number' ? delay : 450);
  }

  function channelIdsFromTable() {
    return $$('#channels-table input[name="channel_ids"]:checked').map(function (input) {
      return parseInt(input.value, 10);
    }).filter(function (id) { return !isNaN(id); });
  }

  function selectedCheckboxes(name) {
    return $$('input[name="' + name + '"]:checked');
  }

  var actions = {
    'sidebar-toggle': function () {
      setSidebar(!document.body.classList.contains('sidebar-open'));
    },
    'sidebar-close': function () {
      setSidebar(false);
    },
    'sidebar-collapse': function () {
      if (window.innerWidth <= 1024) {
        setSidebar(false);
        return;
      }
      setSidebarCollapsed(!document.documentElement.classList.contains('sidebar-collapsed'));
    },
    'bot-webhook-from-base': function (el) {
      var input = document.getElementById('bot-webhook-url');
      var url = el.getAttribute('data-url') || '';
      if (!input || !url) {
        toast('请先在系统信息中配置访问地址', 'warn');
        return;
      }
      input.value = url;
      input.focus();
      toast('已填入 Webhook 地址，点击保存后生效', 'success');
    },
    'bot-clear-token': function () {
      var form = document.querySelector('.js-api-form[data-endpoint="/api/admin/bot"]');
      var payload = form ? collectFormPayload(form) : {};
      payload.token = '';
      payload.clear_token = true;
      payload.enabled = false;
      return api('/api/admin/bot', { method: 'POST', body: payload }).then(function () {
        toast('Bot Token 已清除，Bot 已停止', 'success');
        reloadSoon(500);
      });
    },
    'content-dedupe-apply': function () {
      return api('/api/admin/content/dedupe', { method: 'POST', body: {} }).then(function (result) {
        var stats = result || {};
        toast(
          '整理完成：扫描 ' + (stats.scanned || 0) + ' 条，重复 ' + (stats.duplicates || 0) +
          ' 条，隐藏 ' + (stats.hidden || 0) + ' 条，删除 ' + (stats.deleted || 0) + ' 条',
          'success',
          6000
        );
        reloadSoon(800);
      });
    },
    'rule-preset': function (el) {
      var mode = el.getAttribute('data-mode') === 'reject' ? 'reject' : 'hide';
      return api('/api/admin/content/rules/preset', { method: 'POST', body: { action: mode } }).then(function (result) {
        toast(result && result.created ? '已添加常见广告过滤规则' : '常见广告过滤规则已更新', 'success');
        reloadSoon(400);
      });
    },
    'mtproto-send-code': function () {
      return api('/api/admin/mtproto/login/start', { method: 'POST' }).then(function (result) {
        var status = (result && result.status) || {};
        toast(status.status === 'code_sent' ? '验证码已发送，请查看 Telegram' : '验证码请求已提交', 'success');
      });
    },
    'mtproto-verify': function () {
      var codeInput = document.getElementById('mtproto-code');
      var passwordInput = document.getElementById('mtproto-password');
      var code = codeInput ? codeInput.value.trim() : '';
      if (!code) {
        toast('请先填写 Telegram 验证码', 'warn');
        return Promise.resolve();
      }
      var payload = { code: code, password: passwordInput ? passwordInput.value : '' };
      return api('/api/admin/mtproto/login/verify', { method: 'POST', body: payload }).then(function (result) {
        var status = (result && result.status) || {};
        if (status.status === 'password_required') {
          toast('该账号开启了两步验证，请填写密码后再点一次「验证并登录」', 'warn');
          if (passwordInput) passwordInput.focus();
          return;
        }
        toast('Telegram 用户账号登录成功', 'success');
        reloadSoon(600);
      });
    },
    'mtproto-check': function () {
      return api('/api/admin/mtproto/check', { method: 'POST' }).then(function (result) {
        var status = (result && result.status) || {};
        if (status.connected && status.authorized) {
          toast('连接正常，账号：' + (status.account || '已登录'), 'success');
          reloadSoon(500);
        } else {
          toast('连接未就绪：' + (status.last_error || '请先登录或检查配置'), 'warn');
        }
      });
    },
    'mtproto-logout': function () {
      return api('/api/admin/mtproto/logout', { method: 'POST' }).then(function () {
        toast('已退出 Telegram 用户账号并清除本地会话', 'success');
        reloadSoon(600);
      });
    },
    'theme-toggle': function () {
      toggleTheme();
    },
    'logout-confirm': function (el) {
      confirmDialog({
        title: '退出登录',
        message: '确定要退出当前管理员会话吗？',
        confirmText: '退出登录',
        danger: true
      }).then(function (ok) {
        if (ok) window.location.href = '/logout';
      });
    },
    'copy-text': function (el) {
      var text = el.getAttribute('data-copy') || '';
      if (!text && el.getAttribute('data-copy-target')) {
        var target = document.querySelector(el.getAttribute('data-copy-target'));
        if (target) text = target.textContent || '';
      }
      copyText(text).then(function () {
        toast('已复制到剪贴板', 'success');
      }, function () {
        toast('复制失败，请手动复制', 'error');
      });
    },
    'copy-token': function (el) {
      var token = el.getAttribute('data-token') || '';
      copyText(token).then(function () {
        toast('令牌已复制到剪贴板', 'success');
      }, function () {
        toast('复制失败', 'error');
      });
    },
    'toggle-password': function (el) {
      var targetId = el.getAttribute('data-target');
      var input = targetId ? document.getElementById(targetId) : null;
      if (!input) return;
      var reveal = input.type === 'password';
      input.type = reveal ? 'text' : 'password';
      el.setAttribute('data-visible', reveal ? 'true' : 'false');
      el.setAttribute('aria-pressed', reveal ? 'true' : 'false');
      el.setAttribute('aria-label', reveal ? '隐藏密码' : '显示密码');
    },
    'refresh-page': function () {
      window.location.reload();
    },
    'channel-crawl': function (el) {
      var id = el.getAttribute('data-id');
      return api('/api/admin/channels/' + id + '/crawl', { method: 'POST', body: {} }).then(function () {
        toast('已加入抓取队列', 'success');
        reloadSoon(900);
      });
    },
    'channel-backfill': function (el) {
      var id = el.getAttribute('data-id');
      return api('/api/admin/channels/' + id + '/crawl', { method: 'POST', body: { mode: 'history' } }).then(function () {
        toast('已开始回填历史消息', 'success');
        reloadSoon(900);
      });
    },
    'channel-reseed': function (el) {
      var id = el.getAttribute('data-id');
      return confirmDialog({
        title: '重新初始化频道',
        message: '将按初始模式重新抓取该频道的最新页面，可能覆盖已有抓取状态。继续吗？',
        confirmText: '重新初始化'
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/channels/' + id + '/crawl', { method: 'POST', body: { mode: 'initial' } }).then(function () {
          toast('已提交重新初始化任务', 'success');
          reloadSoon(900);
        });
      });
    },
    'channel-toggle': function (el) {
      var id = el.getAttribute('data-id');
      var nextEnabled = el.getAttribute('data-enabled') !== '1';
      return api('/api/admin/channels/' + id + '/update', { method: 'POST', body: { enabled: nextEnabled } }).then(function () {
        toast(nextEnabled ? '频道已启用' : '频道已暂停', 'success');
        reloadSoon(300);
      });
    },
    'channel-delete': function (el) {
      var id = el.getAttribute('data-id');
      var name = el.getAttribute('data-name') || ('#' + id);
      return confirmDialog({
        title: '删除频道',
        message: '确定删除频道 @' + name + ' 吗？该频道及其全部消息索引将被移除，且无法恢复。',
        confirmText: '删除频道',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/channels/' + id, { method: 'DELETE' }).then(function () {
          toast('频道已删除', 'success');
          reloadSoon(350);
        });
      });
    },
    'channel-bulk-enable': function () {
      return bulkChannels('enable');
    },
    'channel-bulk-pause': function () {
      return bulkChannels('pause');
    },
    'channel-bulk-delete': function () {
      return bulkChannels('delete');
    },
    'discovery-approve': function (el) {
      var username = el.getAttribute('data-username');
      return api('/api/admin/discoveries/' + encodeURIComponent(username) + '/approve', { method: 'POST', body: {} }).then(function () {
        toast('已添加频道 @' + username, 'success');
        removeDiscoveryCard(el);
      });
    },
    'discovery-ignore': function (el) {
      var username = el.getAttribute('data-username');
      return api('/api/admin/discoveries/' + encodeURIComponent(username) + '/ignore', { method: 'POST', body: {} }).then(function () {
        toast('已忽略 @' + username, 'info');
        removeDiscoveryCard(el);
      });
    },
    'discovery-bulk-approve': function () {
      return bulkDiscoveries('approve');
    },
    'discovery-bulk-ignore': function () {
      return bulkDiscoveries('ignore');
    },
    'user-block': function (el) {
      var id = el.getAttribute('data-id');
      var blocked = el.getAttribute('data-blocked') === '1';
      return api('/api/admin/users/' + encodeURIComponent(id) + '/block', { method: 'POST', body: { blocked: blocked } }).then(function () {
        toast(blocked ? '用户已封禁' : '用户已解封', 'success');
        reloadSoon(300);
      });
    },
    'message-delete': function (el) {
      var id = el.getAttribute('data-id');
      return confirmDialog({
        title: '删除消息索引',
        message: '确定从索引中删除这条消息吗？Telegram 上的原始消息不会受到影响。',
        confirmText: '删除',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/messages/' + id + '/delete', { method: 'POST' }).then(function () {
          var card = el.closest('[data-result-id]');
          if (card && card.parentNode) card.parentNode.removeChild(card);
          toast('消息已从索引删除', 'success');
        });
      });
    },
    'token-delete': function (el) {
      var id = el.getAttribute('data-id');
      var name = el.getAttribute('data-name') || '';
      return confirmDialog({
        title: '删除 API 令牌',
        message: '确定删除令牌「' + name + '」吗？使用该令牌的调用将立即失效。',
        confirmText: '删除令牌',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/tokens/' + id, { method: 'DELETE' }).then(function () {
          toast('令牌已删除', 'success');
          reloadSoon(300);
        });
      });
    },
    'settings-save': function () {
      var form = document.getElementById('settings-form');
      if (form) form.requestSubmit ? form.requestSubmit() : form.submit();
    },
    'settings-reset': function () {
      return confirmDialog({
        title: '恢复默认设置',
        message: '确定将所有运行时设置恢复为默认值吗？当前自定义的抓取参数将被覆盖。',
        confirmText: '恢复默认',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/settings/reset', { method: 'POST', body: {} }).then(function () {
          toast('设置已恢复默认值', 'success');
          reloadSoon(500);
        });
      });
    },
    'backup-create': function () {
      return api('/api/admin/backup/create', { method: 'POST', body: {} }).then(function (result) {
        toast('数据库快照已创建', 'success');
        var url = result && (result.download_url || result.url);
        if (url) {
          window.setTimeout(function () { window.location.href = url; }, 500);
        } else {
          reloadSoon(700);
        }
      });
    },
    'maintenance': function (el) {
      var mode = el.getAttribute('data-mode') || '';
      var dangerous = mode === 'purge_logs' || mode === 'apply_retention';
      var labels = {
        optimize: '优化数据库',
        rebuild_fts: '重建全文索引',
        purge_logs: '清理日志',
        apply_retention: '应用消息保留策略'
      };
      var label = labels[mode] || '维护操作';
      var run = function () {
        return api('/api/admin/maintenance', { method: 'POST', body: { action: mode } }).then(function (result) {
          toast(maintenanceSummary(result, label), 'success');
          reloadSoon(700);
        });
      };
      if (!dangerous) return run();
      return confirmDialog({
        title: label,
        message: '此操作会修改或删除数据，且不可撤销。确定继续吗？',
        confirmText: label,
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return run();
      });
    },
    'search-logs-clear': function () {
      return confirmDialog({
        title: '清空搜索日志',
        message: '确定清空全部搜索日志吗？统计数据将无法恢复。',
        confirmText: '清空日志',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/logs/search/clear', { method: 'POST', body: {} }).then(function () {
          toast('搜索日志已清空', 'success');
          reloadSoon(450);
        });
      });
    },
    /* ---------------------------------------------- content management */
    'content-bulk-hide': function () {
      return contentBulk('hide');
    },
    'content-bulk-unhide': function () {
      return contentBulk('unhide');
    },
    'content-bulk-delete': function () {
      var ids = contentIdsFromTable();
      if (!ids.length) { toast('请先勾选要删除的消息', 'warn'); return Promise.resolve(); }
      return confirmDialog({
        title: '批量删除消息',
        message: '确定删除选中的 ' + ids.length + ' 条消息吗？删除后不可恢复，也不会影响 Telegram 上的原始消息。',
        confirmText: '删除 ' + ids.length + ' 条',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return contentBulkIds(ids, 'delete');
      });
    },
    'content-row-hide': function (el) {
      return contentBulkIds([parseInt(el.getAttribute('data-id'), 10)], 'hide');
    },
    'content-row-unhide': function (el) {
      return contentBulkIds([parseInt(el.getAttribute('data-id'), 10)], 'unhide');
    },
    'content-row-delete': function (el) {
      var id = parseInt(el.getAttribute('data-id'), 10);
      return confirmDialog({
        title: '删除消息索引',
        message: '确定删除这条消息吗？删除后不可恢复，Telegram 上的原始消息不会受到影响。',
        confirmText: '删除',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return contentBulkIds([id], 'delete');
      });
    },
    'content-purge': function (el) {
      var mode = el.getAttribute('data-mode') || 'delete';
      var filters = contentFilters();
      var label = mode === 'delete' ? '删除' : '隐藏';
      var totalText = filters.total ? '（当前筛选共 ' + filters.total + ' 条）' : '';
      return confirmDialog({
        title: '按筛选条件' + label + '数据',
        message: '将对当前筛选条件下的全部消息执行' + label + '操作' + totalText + '。' + (mode === 'delete' ? '删除后不可恢复，' : '隐藏后不参与搜索，可稍后在内容管理中恢复，') + '确定继续吗？',
        confirmText: '确认' + label,
        danger: mode === 'delete'
      }).then(function (ok) {
        if (!ok) return null;
        var payload = filters.values;
        payload.action = mode === 'delete' ? 'delete' : 'hide';
        payload.confirm = true;
        return api('/api/admin/messages/purge', { method: 'POST', body: payload }).then(function (result) {
          toast(purgeSummary(result, label), 'success');
          reloadSoon(700);
        });
      });
    },
    /* ------------------------------------------------------ filter rules */
    'rule-toggle': function (el) {
      var id = el.getAttribute('data-id');
      var next = el.getAttribute('data-enabled') !== '1';
      return api('/api/admin/content/rules/' + id, { method: 'PATCH', body: { enabled: next } }).then(function () {
        toast(next ? '规则已启用' : '规则已停用', 'success');
        reloadSoon(400);
      });
    },
    'rule-delete': function (el) {
      var id = el.getAttribute('data-id');
      var name = el.getAttribute('data-name') || '';
      return confirmDialog({
        title: '删除过滤规则',
        message: '确定删除规则「' + name + '」吗？删除后该规则不再影响新抓取的内容。',
        confirmText: '删除规则',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/content/rules/' + id, { method: 'DELETE' }).then(function () {
          toast('规则已删除', 'success');
          reloadSoon(400);
        });
      });
    },
    'rules-apply': function () {
      return confirmDialog({
        title: '应用过滤规则到已有数据',
        message: '将扫描全部历史消息，按已启用的规则隐藏或删除命中的内容。数据量较大时可能耗时较久，确定继续吗？',
        confirmText: '开始扫描',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return api('/api/admin/maintenance', { method: 'POST', body: { action: 'apply_content_rules' } }).then(function (result) {
          toast(rulesApplySummary(result), 'success');
          reloadSoon(900);
        });
      });
    }
  };

  function contentIdsFromTable() {
    return $$('#content-table input[name="message_ids"]:checked').map(function (input) {
      return parseInt(input.value, 10);
    }).filter(function (id) { return !isNaN(id); });
  }

  function contentBulkIds(ids, action) {
    ids = ids.filter(function (id) { return !isNaN(id); });
    if (!ids.length) {
      toast('请先勾选要操作的消息', 'warn');
      return Promise.resolve();
    }
    return api('/api/admin/messages/bulk', { method: 'POST', body: { ids: ids, action: action } }).then(function (result) {
      var count = result && (result.affected || result.updated || result.deleted || result.hidden || result.count);
      var label = action === 'delete' ? '已删除 ' : action === 'hide' ? '已隐藏 ' : '已取消隐藏 ';
      toast(label + (count || ids.length) + ' 条消息', 'success');
      reloadSoon(450);
    });
  }

  function contentBulk(action) {
    var ids = contentIdsFromTable();
    if (!ids.length) {
      toast('请先勾选要操作的消息', 'warn');
      return Promise.resolve();
    }
    if (action === 'delete') {
      return confirmDialog({
        title: '批量删除消息',
        message: '确定删除选中的 ' + ids.length + ' 条消息吗？删除后不可恢复。',
        confirmText: '删除 ' + ids.length + ' 条',
        danger: true
      }).then(function (ok) {
        if (!ok) return null;
        return contentBulkIds(ids, 'delete');
      });
    }
    return contentBulkIds(ids, action);
  }

  function contentFilters() {
    var form = document.getElementById('content-filter-form');
    var values = { q: '', channel: '', media: 'all', hidden: 'all', date_from: '', date_to: '' };
    if (form) {
      Object.keys(values).forEach(function (name) {
        var el = form.querySelector('[name="' + name + '"]');
        if (el) values[name] = el.value;
      });
    }
    var hiddenRaw = values.hidden;
    values.hidden = hiddenRaw === 'hidden' ? true : (hiddenRaw === 'visible' ? false : null);
    var totalEl = document.querySelector('[data-content-total]');
    var total = totalEl ? (totalEl.textContent || '').trim() : '';
    return { values: values, total: total };
  }

  function purgeSummary(result, label) {
    if (!result || typeof result !== 'object') return '批量' + label + '已完成';
    var parts = [];
    if (result.affected !== undefined) parts.push('处理 ' + result.affected + ' 条');
    if (result.scanned !== undefined) parts.push('扫描 ' + result.scanned + ' 条');
    if (result.deleted !== undefined) parts.push('删除 ' + result.deleted + ' 条');
    if (result.hidden !== undefined) parts.push('隐藏 ' + result.hidden + ' 条');
    if (result.updated !== undefined && result.hidden === undefined) parts.push('更新 ' + result.updated + ' 条');
    return '批量' + label + '完成' + (parts.length ? '：' + parts.join('，') : '');
  }

  function maintenanceSummary(result, label) {
    if (!result || typeof result !== 'object') return label + '完成';
    var parts = [];
    if (result.deleted !== undefined) parts.push('删除 ' + result.deleted + ' 条');
    if (result.crawl_logs !== undefined) parts.push('抓取日志 ' + result.crawl_logs + ' 条');
    if (result.search_logs !== undefined) parts.push('搜索日志 ' + result.search_logs + ' 条');
    if (result.scanned !== undefined) parts.push('扫描 ' + result.scanned + ' 条');
    if (result.hidden !== undefined) parts.push('隐藏 ' + result.hidden + ' 条');
    if (result.note) parts.push(String(result.note));
    return label + '完成' + (parts.length ? '：' + parts.join('，') : '');
  }

  function rulesApplySummary(result) {
    if (!result || typeof result !== 'object') return '过滤规则已应用到已有数据';
    var parts = [];
    if (result.scanned !== undefined) parts.push('扫描 ' + result.scanned + ' 条');
    if (result.deleted !== undefined) parts.push('删除 ' + result.deleted + ' 条');
    if (result.hidden !== undefined) parts.push('隐藏 ' + result.hidden + ' 条');
    if (result.matched !== undefined && result.scanned === undefined) parts.push('命中 ' + result.matched + ' 条');
    return '规则应用完成' + (parts.length ? '：' + parts.join('，') : '');
  }

  function bulkChannels(mode) {
    var ids = channelIdsFromTable();
    if (!ids.length) {
      toast('请先勾选要操作的频道', 'warn');
      return Promise.resolve();
    }
    var action = mode === 'pause' ? 'disable' : mode;
    var execute = function () {
      return api('/api/admin/channels/bulk', { method: 'POST', body: { ids: ids, action: action } }).then(function (result) {
        var count = result && (result.affected || result.updated || result.deleted || result.count);
        toast((mode === 'delete' ? '已删除 ' : mode === 'enable' ? '已启用 ' : '已暂停 ') + (count || ids.length) + ' 个频道', 'success');
        reloadSoon(450);
      });
    };
    if (mode !== 'delete') return execute();
    return confirmDialog({
      title: '批量删除频道',
      message: '确定删除选中的 ' + ids.length + ' 个频道吗？其消息索引将一并移除，且无法恢复。',
      confirmText: '删除 ' + ids.length + ' 个频道',
      danger: true
    }).then(function (ok) {
      if (!ok) return null;
      return execute();
    });
  }

  function bulkDiscoveries(action) {
    var boxes = selectedCheckboxes('discovery_usernames');
    var usernames = boxes.map(function (input) { return input.value; });
    if (!usernames.length) {
      toast('请先勾选要处理的频道', 'warn');
      return Promise.resolve();
    }
    return api('/api/admin/discoveries/bulk', { method: 'POST', body: { usernames: usernames, action: action } }).then(function (result) {
      var count = result && (result.affected || result.updated || result.added || result.count);
      toast((action === 'approve' ? '已批量添加 ' : '已批量忽略 ') + (count || usernames.length) + ' 个频道', 'success');
      reloadSoon(450);
    });
  }

  function removeDiscoveryCard(el) {
    var card = el.closest('[data-discovery]');
    if (card && card.parentNode) {
      card.parentNode.removeChild(card);
      updateBulkCount('discovery_usernames');
    }
  }

  function updateBulkCount(name) {
    var count = selectedCheckboxes(name).length;
    $$('[data-bulk-count]').forEach(function (el) { el.textContent = count; });
    $$('[data-bulk-bar]').forEach(function (bar) {
      if (count > 0) bar.removeAttribute('hidden');
      else bar.setAttribute('hidden', '');
    });
  }

  /* -------------------------------------------------------------- events */
  document.addEventListener('click', function (event) {
    var menuToggle = event.target.closest('[data-menu-toggle]');
    if (menuToggle) {
      event.preventDefault();
      toggleMenu(menuToggle.getAttribute('data-menu-toggle'));
      return;
    }
    if (!event.target.closest('[data-menu]')) closeMenus(null);

    var modalOpen = event.target.closest('[data-modal-open]');
    if (modalOpen) {
      event.preventDefault();
      openModal(modalOpen.getAttribute('data-modal-open'));
      return;
    }

    var modalClose = event.target.closest('[data-modal-close]');
    if (modalClose) {
      event.preventDefault();
      var layer = modalClose.closest('.modal-layer');
      closeLayer(layer);
      return;
    }

    if (event.target.classList.contains('modal-layer') && event.target.hasAttribute('data-modal')) {
      closeLayer(event.target);
      return;
    }

    var actionEl = event.target.closest('[data-action]');
    if (!actionEl) return;
    var name = actionEl.getAttribute('data-action');
    var handler = actions[name];
    if (!handler) return;
    event.preventDefault();
    if (actionEl.getAttribute('data-busy') === 'true') return;
    var needsConfirm = actionEl.hasAttribute('data-confirm');
    var run = function () {
      setBusy(actionEl, true);
      var promise;
      try {
        promise = handler(actionEl);
      } catch (error) {
        promise = Promise.reject(error);
      }
      Promise.resolve(promise).catch(function (error) {
        toast(error.message || '操作失败', 'error');
      }).then(function () {
        setBusy(actionEl, false);
      });
    };
    if (needsConfirm) {
      confirmDialog({
        title: actionEl.getAttribute('data-confirm-title') || '确认操作',
        message: actionEl.getAttribute('data-confirm'),
        confirmText: actionEl.getAttribute('data-confirm-text') || '确认',
        danger: actionEl.hasAttribute('data-confirm-danger')
      }).then(function (ok) {
        if (ok) run();
      });
    } else {
      run();
    }
  });

  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (form.matches('.js-api-form')) {
      handleApiForm(form, event);
      return;
    }
    if (form.id === 'settings-form') {
      handleSettingsForm(form, event);
      return;
    }
    if (form.hasAttribute('data-busy-on-submit')) {
      var submit = form.querySelector('[type="submit"]');
      setBusy(submit, true);
    }
  });

  document.addEventListener('change', function (event) {
    var el = event.target;
    if (el.matches('[data-auto-submit]')) {
      var form = el.closest('form');
      if (form) form.submit();
      return;
    }
    if (el.name && ['channel_ids', 'message_ids', 'discovery_usernames'].indexOf(el.name) !== -1) {
      refreshSelection(el.name);
    }
  });

  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') {
      var layers = visibleLayers();
      if (layers.length) {
        event.preventDefault();
        var top = layers[layers.length - 1];
        if (top === modalRoot && typeof dynamicClose === 'function') dynamicClose();
        else closeLayer(top);
        return;
      }
      if (document.body.classList.contains('sidebar-open')) {
        setSidebar(false);
        return;
      }
      closeMenus(null);
    }
    trapFocus(event);
  });

  window.addEventListener('resize', function () {
    if (window.innerWidth > 1024 && document.body.classList.contains('sidebar-open')) {
      setSidebar(false);
    }
  });

  /* -------------------------------------------------------------- charts */
  var chartData = [];
  var chartGeometry = null;
  var chartTooltip = null;
  var chartResizeTimer = null;
  var chartObserver = null;
  var chartThemeBound = false;
  var CHART_PALETTES = {
    light: {
      line: '#2f9e88',
      areaTop: 'rgba(47, 158, 136, 0.26)',
      areaBottom: 'rgba(47, 158, 136, 0)',
      grid: 'rgba(23, 33, 48, 0.09)',
      axis: '#77839a',
      dotFill: '#ffffff'
    },
    dark: {
      line: '#63cbaa',
      areaTop: 'rgba(99, 203, 170, 0.24)',
      areaBottom: 'rgba(99, 203, 170, 0)',
      grid: 'rgba(226, 232, 240, 0.1)',
      axis: '#94a3b8',
      dotFill: '#131c2b'
    }
  };

  function niceMax(value) {
    if (!isFinite(value) || value <= 0) return 4;
    var exponent = Math.floor(Math.log(value) / Math.LN10);
    var base = Math.pow(10, exponent);
    var steps = [1, 2, 2.5, 5, 10];
    for (var i = 0; i < steps.length; i += 1) {
      var candidate = steps[i] * base;
      if (value <= candidate * 1.05) return candidate;
    }
    return base * 10;
  }

  function axisLabel(value) {
    if (value >= 1000000) return trimZero(value / 1000000) + 'M';
    if (value >= 1000) return trimZero(value / 1000) + 'k';
    return String(Math.round(value));
  }

  function drawChart() {
    var canvas = document.getElementById('message-chart');
    if (!canvas) return;
    var wrap = canvas.parentNode;
    var width = Math.max(260, Math.round(wrap.clientWidth || 640));
    var height = 236;
    var dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    canvas.style.width = width + 'px';
    canvas.style.height = height + 'px';
    var ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    var theme = currentTheme();
    var palette = CHART_PALETTES[theme];
    if (!chartData.length) {
      ctx.fillStyle = palette.axis;
      ctx.font = '12px -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('暂无趋势数据', width / 2, height / 2);
      chartGeometry = null;
      return;
    }
    var pad = { left: 42, right: 12, top: 16, bottom: 28 };
    var plotW = width - pad.left - pad.right;
    var plotH = height - pad.top - pad.bottom;
    var maxValue = niceMax(Math.max.apply(null, chartData.map(function (item) { return item.count; })));
    ctx.font = '11px -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif';
    ctx.lineWidth = 1;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    for (var i = 0; i <= 4; i += 1) {
      var y = pad.top + plotH - (plotH * i) / 4;
      ctx.strokeStyle = palette.grid;
      ctx.beginPath();
      ctx.moveTo(pad.left, y + 0.5);
      ctx.lineTo(width - pad.right, y + 0.5);
      ctx.stroke();
      ctx.fillStyle = palette.axis;
      ctx.fillText(axisLabel((maxValue * i) / 4), pad.left - 9, y);
    }
    var labelStep = Math.max(1, Math.ceil(chartData.length / 6));
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    chartData.forEach(function (item, index) {
      if (index % labelStep !== 0 && index !== chartData.length - 1) return;
      var x = pad.left + (chartData.length === 1 ? plotW / 2 : (plotW * index) / (chartData.length - 1));
      ctx.fillStyle = palette.axis;
      var label = String(item.day || '');
      ctx.fillText(label.slice(5) || label, x, pad.top + plotH + 8);
    });
    var points = chartData.map(function (item, index) {
      var x = pad.left + (chartData.length === 1 ? plotW / 2 : (plotW * index) / (chartData.length - 1));
      var y = pad.top + plotH - (Number(item.count) / maxValue) * plotH;
      return { x: x, y: y, value: Number(item.count), label: String(item.day || '') };
    });
    var gradient = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
    gradient.addColorStop(0, palette.areaTop);
    gradient.addColorStop(1, palette.areaBottom);
    ctx.beginPath();
    ctx.moveTo(points[0].x, pad.top + plotH);
    points.forEach(function (point) { ctx.lineTo(point.x, point.y); });
    ctx.lineTo(points[points.length - 1].x, pad.top + plotH);
    ctx.closePath();
    ctx.fillStyle = gradient;
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(points[0].x, points[0].y);
    for (var p = 1; p < points.length; p += 1) {
      var previous = points[p - 1];
      var current = points[p];
      var midX = (previous.x + current.x) / 2;
      ctx.bezierCurveTo(midX, previous.y, midX, current.y, current.x, current.y);
    }
    ctx.strokeStyle = palette.line;
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.stroke();
    points.forEach(function (point) {
      ctx.beginPath();
      ctx.arc(point.x, point.y, 2.6, 0, Math.PI * 2);
      ctx.fillStyle = palette.line;
      ctx.fill();
      ctx.beginPath();
      ctx.arc(point.x, point.y, 1.1, 0, Math.PI * 2);
      ctx.fillStyle = palette.dotFill;
      ctx.fill();
    });
    chartGeometry = { points: points, width: width, height: height };
  }

  function ensureChartTooltip() {
    var canvas = document.getElementById('message-chart');
    if (!canvas || chartTooltip) return chartTooltip;
    var wrap = canvas.parentNode;
    chartTooltip = wrap.querySelector('.chart-tooltip');
    if (!chartTooltip) {
      chartTooltip = document.createElement('div');
      chartTooltip.className = 'chart-tooltip';
      chartTooltip.setAttribute('hidden', '');
      wrap.appendChild(chartTooltip);
    }
    return chartTooltip;
  }

  function initChart() {
    var canvas = document.getElementById('message-chart');
    if (!canvas) return;
    var dataEl = document.getElementById('dashboard-chart-data');
    if (dataEl) {
      try {
        var parsed = JSON.parse(dataEl.textContent || '[]');
        if (Array.isArray(parsed)) chartData = parsed;
        else if (parsed && Array.isArray(parsed.days)) chartData = parsed.days;
      } catch (error) {
        chartData = [];
      }
    }
    chartData = chartData.filter(function (item) {
      return item && typeof item === 'object' && typeof item.day === 'string';
    }).map(function (item) {
      return { day: item.day, count: Number(item.count) || 0 };
    });
    chartTooltip = null;
    drawChart();
    ensureChartTooltip();
    if (chartObserver) {
      chartObserver.disconnect();
      chartObserver = null;
    }
    var wrap = canvas.parentNode;
    if (window.ResizeObserver && wrap) {
      chartObserver = new ResizeObserver(function () {
        window.clearTimeout(chartResizeTimer);
        chartResizeTimer = window.setTimeout(drawChart, 80);
      });
      chartObserver.observe(wrap);
    } else {
      window.addEventListener('resize', function () {
        window.clearTimeout(chartResizeTimer);
        chartResizeTimer = window.setTimeout(drawChart, 120);
      });
    }
    canvas.addEventListener('mousemove', function (event) {
      if (!chartGeometry) return;
      var rect = canvas.getBoundingClientRect();
      var x = event.clientX - rect.left;
      var nearest = chartGeometry.points[0];
      var distance = Math.abs(nearest.x - x);
      chartGeometry.points.forEach(function (point) {
        var next = Math.abs(point.x - x);
        if (next < distance) {
          nearest = point;
          distance = next;
        }
      });
      var tooltip = ensureChartTooltip();
      if (!tooltip) return;
      tooltip.textContent = '';
      var label = document.createElement('div');
      label.className = 'chart-tooltip__label';
      label.textContent = nearest.label;
      var value = document.createElement('div');
      value.className = 'chart-tooltip__value';
      value.textContent = formatCount(nearest.value) + ' 条消息';
      tooltip.appendChild(label);
      tooltip.appendChild(value);
      tooltip.style.left = nearest.x + 'px';
      tooltip.style.top = nearest.y + 'px';
      tooltip.removeAttribute('hidden');
    });
    canvas.addEventListener('mouseleave', function () {
      if (chartTooltip) chartTooltip.setAttribute('hidden', '');
    });
    if (!chartThemeBound) {
      document.addEventListener('themechange', drawChart);
      chartThemeBound = true;
    }
  }

  /* ----------------------------------------------------------- dashboard */
  function lookupPath(source, path) {
    var current = source;
    var parts = path.split('.');
    for (var i = 0; i < parts.length; i += 1) {
      if (current === null || current === undefined || typeof current !== 'object') return undefined;
      current = current[parts[i]];
    }
    return current;
  }

  function statText(path, value) {
    if (/size$/.test(path)) return formatBytes(value);
    if (/ms$/.test(path)) {
      var ms = Number(value);
      if (!isFinite(ms)) return String(value);
      return ms >= 1000 ? (ms / 1000).toFixed(1) + 's' : Math.round(ms) + 'ms';
    }
    return formatCount(value);
  }

  function applyDashboardStats(payload) {
    var stats = payload && payload.stats ? payload.stats : payload;
    if (!stats || typeof stats !== 'object') return;
    $$('[data-stat]').forEach(function (el) {
      var path = el.getAttribute('data-stat');
      var value = lookupPath(stats, path);
      if (value === undefined || value === null) return;
      var text = statText(path, value);
      if (el.textContent.trim() !== text) {
        el.textContent = text;
        var card = el.closest('.stat-card');
        if (card) {
          card.classList.remove('is-updated');
          void card.offsetWidth;
          card.classList.add('is-updated');
        }
      }
    });
    if (payload && Array.isArray(payload.chart_days) && payload.chart_days.length) {
      chartData = payload.chart_days;
      drawChart();
    }
    if (payload && payload.crawl && typeof payload.crawl === 'object') {
      $$('[data-crawl-stat]').forEach(function (el) {
        var key = el.getAttribute('data-crawl-stat');
        if (payload.crawl[key] !== undefined) el.textContent = formatCount(payload.crawl[key]);
      });
    }
  }

  var dashboardPollTimer = null;
  var dashboardPollActive = false;

  function stopDashboardPolling() {
    dashboardPollActive = false;
    if (dashboardPollTimer) {
      window.clearTimeout(dashboardPollTimer);
      dashboardPollTimer = null;
    }
  }

  function scheduleDashboardTick() {
    if (!dashboardPollActive || document.hidden) return;
    if (dashboardPollTimer) window.clearTimeout(dashboardPollTimer);
    dashboardPollTimer = window.setTimeout(runDashboardTick, 15000);
  }

  function runDashboardTick() {
    if (!dashboardPollActive) return;
    api('/api/admin/dashboard').then(function (payload) {
      if (dashboardPollActive) applyDashboardStats(payload);
    }).catch(function () {
      /* polling errors stay silent; explicit actions surface their own errors */
    }).then(scheduleDashboardTick);
  }

  function initDashboardPolling() {
    stopDashboardPolling();
    if (!document.getElementById('dashboard-page')) return;
    dashboardPollActive = true;
    scheduleDashboardTick();
  }

  document.addEventListener('visibilitychange', function () {
    if (!dashboardPollActive) return;
    if (document.hidden) {
      if (dashboardPollTimer) {
        window.clearTimeout(dashboardPollTimer);
        dashboardPollTimer = null;
      }
      return;
    }
    runDashboardTick();
  });

  /* ------------------------------------------------------- fast navigation */
  var navCache = new Map();
  var navInFlight = new Map();
  var navSequence = 0;
  var navProgress = document.getElementById('nav-progress');

  function isNavigableLink(link) {
    if (!link || link.hasAttribute('target') || link.hasAttribute('download')) return false;
    if (link.getAttribute('data-action') || link.getAttribute('data-modal-open')) return false;
    var href = link.getAttribute('href') || '';
    if (!href || href.charAt(0) === '#' || href.indexOf('mailto:') === 0 || href.indexOf('javascript:') === 0) return false;
    var url;
    try {
      url = new URL(href, window.location.href);
    } catch (error) {
      return false;
    }
    if (url.origin !== window.location.origin) return false;
    if (url.pathname === window.location.pathname && url.search === window.location.search) return false;
    var path = url.pathname;
    if (path.indexOf('/api/') === 0 || path.indexOf('/static/') === 0) return false;
    if (path === '/logout' || path === '/login' || path === '/favicon.ico') return false;
    if (path.indexOf('/docs') === 0 || path.indexOf('/telegram/') === 0) return false;
    return true;
  }

  function cachePage(url, html) {
    navCache.set(url, { html: html, at: Date.now() });
    while (navCache.size > 20) {
      var oldest = navCache.keys().next();
      if (oldest.done) break;
      navCache.delete(oldest.value);
    }
  }

  function fetchPage(url) {
    var cached = navCache.get(url);
    if (cached && Date.now() - cached.at < 30000) {
      return Promise.resolve(cached.html);
    }
    if (navInFlight.has(url)) return navInFlight.get(url);
    var request = fetch(url, {
      credentials: 'same-origin',
      headers: { 'Accept': 'text/html', 'X-TGSearch-Navigation': '1' }
    }).then(function (response) {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      var finalUrl = new URL(response.url);
      if (finalUrl.pathname === '/login') throw new Error('需要重新登录');
      var type = response.headers.get('content-type') || '';
      if (type.indexOf('text/html') === -1) throw new Error('不是 HTML 页面');
      return response.text();
    }).then(function (html) {
      cachePage(url, html);
      return html;
    }).finally(function () {
      navInFlight.delete(url);
    });
    navInFlight.set(url, request);
    return request;
  }

  function prefetchPage(url) {
    if (navCache.has(url) || navInFlight.has(url)) return;
    fetchPage(url).catch(function () { /* prefetch errors are silent */ });
  }

  function setNavProgress(active) {
    if (navProgress) navProgress.classList.toggle('is-active', !!active);
    document.documentElement.classList.toggle('is-navigating', !!active);
  }

  function closeTransientLayers() {
    $$('.modal-layer').forEach(function (layer) {
      if (!layer.hasAttribute('hidden')) layer.setAttribute('hidden', '');
    });
    document.body.classList.remove('modal-open');
    closeMenus(null);
  }

  function swapPage(html, url, push) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var newMain = doc.querySelector('.app__main');
    if (!newMain || doc.querySelector('.auth-shell')) throw new Error('无法加载后台页面');
    var currentNav = $('.sidebar__nav');
    var newNav = doc.querySelector('.sidebar__nav');
    var navScroll = currentNav ? currentNav.scrollTop : 0;
    closeTransientLayers();
    if (currentNav && newNav) {
      currentNav.innerHTML = newNav.innerHTML;
      currentNav.scrollTop = navScroll;
    }
    var currentFooter = $('.sidebar__footer');
    var newFooter = doc.querySelector('.sidebar__footer');
    if (currentFooter && newFooter) currentFooter.innerHTML = newFooter.innerHTML;
    var currentMain = $('.app__main');
    if (!currentMain) throw new Error('后台布局缺失');
    currentMain.replaceWith(document.importNode(newMain, true));
    var currentModals = document.getElementById('page-modals');
    var newModals = doc.getElementById('page-modals');
    if (currentModals) currentModals.innerHTML = newModals ? newModals.innerHTML : '';
    document.title = doc.title || document.title;
    if (push) window.history.pushState({ tgsearch: true, url: url }, '', url);
    setSidebar(false);
    window.scrollTo(0, 0);
    initPage();
  }

  function navigate(url, options) {
    var opts = options || {};
    var sequence = ++navSequence;
    setNavProgress(true);
    return fetchPage(url).then(function (html) {
      if (sequence !== navSequence) return;
      swapPage(html, url, opts.push !== false);
    }).catch(function () {
      if (sequence !== navSequence) return;
      window.location.href = url;
    }).finally(function () {
      if (sequence === navSequence) setNavProgress(false);
    });
  }

  function initNavigation() {
    document.addEventListener('click', function (event) {
      if (event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      var link = event.target.closest('a[href]');
      if (!link || !isNavigableLink(link)) return;
      event.preventDefault();
      navigate(link.href);
    });

    var prefetchTimer = null;
    document.addEventListener('pointerover', function (event) {
      var link = event.target.closest('a[href]');
      if (!link || !link.closest('.sidebar, .topbar') || !isNavigableLink(link)) return;
      if (prefetchTimer) window.clearTimeout(prefetchTimer);
      prefetchTimer = window.setTimeout(function () { prefetchPage(link.href); }, 140);
    }, { passive: true });
    document.addEventListener('focusin', function (event) {
      var link = event.target.closest('a[href]');
      if (link && isNavigableLink(link)) prefetchPage(link.href);
    });
    window.addEventListener('popstate', function () {
      navigate(window.location.href, { push: false });
    });
  }

  /* ------------------------------------------------------------ page init */
  function initQueryFlash() {
    var params = new URLSearchParams(window.location.search);
    if (params.get('ok') === '1' || params.get('ok') === 'true') {
      toast('操作已成功完成', 'success');
      params.delete('ok');
      var clean = window.location.pathname + (params.toString() ? '?' + params.toString() : '');
      window.history.replaceState(null, '', clean);
    } else if (params.get('error')) {
      toast(params.get('error'), 'error');
      params.delete('error');
      var cleanError = window.location.pathname + (params.toString() ? '?' + params.toString() : '');
      window.history.replaceState(null, '', cleanError);
    }
  }

  function refreshSelection(name) {
    var boxes = $$('input[name="' + name + '"]');
    var checked = boxes.filter(function (box) { return box.checked; }).length;
    $$('[data-check-all="' + name + '"]').forEach(function (master) {
      master.checked = boxes.length > 0 && checked === boxes.length;
      master.indeterminate = checked > 0 && checked < boxes.length;
    });
    var countEl = $('[data-selected-count="' + name + '"]');
    if (countEl) countEl.textContent = checked;
    $$('[data-bulk-count]').forEach(function (node) { node.textContent = checked; });
    $$('[data-bulk-bar]').forEach(function (bar) {
      if (checked > 0) bar.removeAttribute('hidden');
      else bar.setAttribute('hidden', '');
    });
  }

  function initCheckAll() {
    $$('[data-check-all]').forEach(function (master) {
      master.addEventListener('change', function () {
        var name = master.getAttribute('data-check-all');
        $$('input[name="' + name + '"]').forEach(function (box) { box.checked = master.checked; });
        refreshSelection(name);
      });
    });
  }

  function initSyntaxChips() {
    $$('[data-syntax]').forEach(function (chip) {
      chip.addEventListener('click', function () {
        var form = document.querySelector('.search-hero__form');
        var input = form ? form.querySelector('input[name="q"]') : null;
        if (!input) return;
        var snippet = chip.getAttribute('data-syntax') || '';
        var value = input.value.trim();
        input.value = value ? value + ' ' + snippet : snippet;
        input.focus();
      });
    });
  }

  function initPage() {
    updateSidebarCollapseButton();
    initSidebarLabels();
    initChart();
    initDashboardPolling();
    initQueryFlash();
    initCheckAll();
    initSyntaxChips();
    var active = document.activeElement;
    if (active && active.classList.contains('modal-layer')) active.blur();
  }

  function init() {
    initNavigation();
    initPage();
  }

  /* expose a tiny surface for debugging / future inline scripts */
  window.tgsearch = {
    api: api,
    toast: toast,
    escapeHtml: escapeHtml,
    confirm: confirmDialog,
    openModal: openModal,
    closeModal: closeModalByName,
    navigate: navigate,
    initPage: initPage,
    prefetch: prefetchPage
  };
  window.toast = toast;

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
