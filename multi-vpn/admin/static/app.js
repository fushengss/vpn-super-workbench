'use strict';

const byId = (id) => document.getElementById(id);
const state = { instances: [], rules: [], clash: {} };
let loaded = false;
let busy = false;
let refreshing = false;
let version = 0;
let draft = null;
let draftBase = '';
let pendingRemove = null;
let pendingSubscriptionRemove = null;
let pendingDefaultSubscription = null;
let desktopSession = 0;
let desktopPassword = '';
let desktopInstance = null;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className, handler) {
  const node = element('button', className, text);
  node.type = 'button';
  node.addEventListener('click', handler);
  return node;
}

function instancePath(id, suffix = '') {
  return `/api/instances/${encodeURIComponent(id)}${suffix}`;
}

async function api(path, { method = 'GET', data } = {}) {
  const headers = { Accept: 'application/json', 'X-VPN-Admin': '1' };
  const options = { method, headers, cache: 'no-store' };
  if (data !== undefined) {
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json().catch(() => null);
  if (!response.ok) throw new Error(result?.error || `操作失败（HTTP ${response.status}）`);
  return result;
}

function setMessage(id, message, success = false) {
  const node = byId(id);
  node.textContent = message || '';
  node.hidden = !message;
  node.classList.toggle('success', success);
}

function setState(result) {
  if (!Array.isArray(result?.instances) || !Array.isArray(result?.rules)) {
    throw new Error('后台返回的数据格式不正确。');
  }
  Object.assign(state, result);
  loaded = true;
  byId('last-refresh').textContent = `最后刷新 ${new Date().toLocaleTimeString('zh-CN')}`;
  renderSummary();
  renderInstances();
  renderSubscriptions();
  const routingActive = byId('rules-body').contains(document.activeElement);
  if (!routingActive) renderRules();
  renderControls();
}

async function refresh({ silent = false } = {}) {
  if (refreshing || busy) return;
  refreshing = true;
  const lastVersion = version;
  renderControls();
  try {
    const result = await api('/api/state');
    if (lastVersion !== version) return;
    setState(result);
    if (!silent) setMessage('notice', '');
  } catch (error) {
    if (lastVersion === version && (!silent || !loaded)) setMessage('notice', error.message);
  } finally {
    refreshing = false;
    renderControls();
  }
}

async function mutate(path, options) {
  if (busy) throw new Error('请等待当前操作完成。');
  busy = true;
  version += 1;
  renderControls();
  try {
    const result = await api(path, options);
    setState(Array.isArray(result?.instances) ? result : await api('/api/state'));
  } finally {
    busy = false;
    renderControls();
  }
}

function renderControls() {
  byId('refresh-button').disabled = busy || refreshing;
  byId('add-instance').disabled = busy || !loaded;
  const subscriptionsAvailable = Array.isArray(state.subscriptions);
  byId('add-subscription').disabled = busy || !subscriptionsAvailable;
  const subscriptionDefault = byId('subscription-default');
  subscriptionDefault.disabled = busy || !subscriptionsAvailable;
  const pendingOption = subscriptionDefault.selectedOptions[0];
  byId('save-subscription-default').disabled = subscriptionDefault.disabled || !pendingDefaultSubscription
    || !pendingOption || pendingOption.disabled;
  renderDefaultSubscriptionStatus();
  byId('add-rule').disabled = busy || !loaded || state.instances.length === 0;
  const save = byId('save-rules');
  save.disabled = busy || !loaded || (!draft && !state.clash?.active) || hasRuleConflict();
  save.textContent = loaded && !draft ? '重新应用' : '保存并应用';
  byId('discard-rules').hidden = !draft;
  byId('discard-rules').disabled = busy;
  for (const control of document.querySelectorAll('[data-operation]')) {
    control.disabled = busy || control.dataset.unavailable === 'true';
  }
  for (const control of byId('rules-body').querySelectorAll('input, select, button')) {
    control.disabled = busy || control.dataset.unavailable === 'true';
  }
  byId('rules-hint').textContent = hasRuleConflict()
    ? '后台规则已更新。请放弃当前修改，再基于最新规则编辑。'
    : draft ? '有未保存的修改。保存后会应用到 Clash。'
      : '支持单个 IP 或 CIDR 网段，例如 192.0.2.90 或 192.0.2.0/24。';
}

function renderSubscriptions() {
  const container = byId('subscriptions-body');
  const subscriptions = state.subscriptions;
  const current = state.defaultSubscription || 'direct';
  const snapshot = JSON.stringify([subscriptions, current]);
  if (container.dataset.snapshot === snapshot) return;
  container.replaceChildren();
  container.dataset.snapshot = snapshot;
  const select = byId('subscription-default');
  const direct = element('option', '', '直连（DIRECT）');
  direct.value = 'direct';
  select.replaceChildren(direct);
  if (!Array.isArray(subscriptions) || !subscriptions.length) {
    pendingDefaultSubscription = null;
    container.append(element('p', 'empty', subscriptions ? '还没有订阅。' : '后台暂未提供订阅列表。'));
    return;
  }
  for (const subscription of subscriptions) {
    const name = subscription.name || subscription.id;
    const row = element('article', 'subscription-row');
    const identity = element('div', 'instance-identity');
    const icon = element('span', 'client-icon subscription', '订');
    icon.setAttribute('aria-hidden', 'true');
    const title = element('div');
    title.append(element('strong', 'instance-name', name),
      element('span', 'instance-kind', subscription.source === 'verge' ? '来自 Clash Verge' : '从后台导入'));
    identity.append(icon, title);

    const status = element('div', 'instance-status');
    if (subscription.id === current || subscription.default) status.append(instancePill('默认出口', 'good'));
    if (typeof subscription.nodeCount === 'number') status.append(instancePill(`${subscription.nodeCount} 个节点`, 'neutral'));
    if (subscription.enabled === false) status.append(instancePill('不可用', 'wait'));

    const actions = element('div', 'instance-actions');
    if (subscription.source === 'local') {
      const remove = button('移除', 'button small secondary', () => confirmRemoveSubscription(subscription));
      remove.dataset.operation = 'true';
      remove.setAttribute('aria-label', `移除 ${name}`);
      actions.append(remove);
    }
    row.append(identity, status, actions);
    container.append(row);

    const option = element('option', '', name);
    option.value = subscription.id;
    option.disabled = subscription.enabled === false;
    select.append(option);
  }
  if (pendingDefaultSubscription === current ||
    (pendingDefaultSubscription && !Array.from(select.options).some((option) => option.value === pendingDefaultSubscription))) {
    pendingDefaultSubscription = null;
  }
  select.value = pendingDefaultSubscription || current;
}

function subscriptionLabel(id) {
  if (id === 'direct') return '直连（DIRECT）';
  const subscription = state.subscriptions?.find((item) => item.id === id);
  return subscription?.name || id;
}

function renderDefaultSubscriptionStatus() {
  if (!Array.isArray(state.subscriptions)) return;
  const current = subscriptionLabel(state.defaultSubscription || 'direct');
  const clash = state.clash || {};
  const label = clash.active && clash.mode === 'rule' && clash.tun && !clash.detail ? '已应用出口' : '已保存出口';
  byId('subscription-default-current').textContent = `${label} · ${current}`;
  const pending = byId('subscription-default-pending');
  pending.hidden = !pendingDefaultSubscription;
  pending.textContent = pendingDefaultSubscription ? `待应用 · ${subscriptionLabel(pendingDefaultSubscription)}` : '';
}

function confirmRemoveSubscription(subscription) {
  pendingSubscriptionRemove = subscription;
  byId('remove-subscription-description').textContent = `移除 ${subscription.name || subscription.id}。`;
  setMessage('remove-subscription-error', '');
  byId('remove-subscription-dialog').showModal();
}

function renderSummary() {
  byId('running-count').textContent = state.instances.filter((item) => item.status === 'running').length;
  byId('instance-count').textContent = `共 ${state.instances.length} 个实例`;
  byId('login-count').textContent = state.instances.filter((item) => item.loginStatus === 'connected').length;
  const clash = state.clash || {};
  const ready = clash.active && clash.tun && clash.mode === 'rule';
  const clashStatus = byId('clash-status');
  clashStatus.textContent = ready ? '规则 · TUN 已启用' : clash.active ? '已连接 Clash' : '未连接 Clash';
  clashStatus.classList.toggle('online', ready);
  const details = [clash.profile, clash.detail].filter(Boolean);
  byId('clash-profile').textContent = details.join(' · ');
}

function instancePill(label, style) {
  return element('span', `status-pill ${style || ''}`, label);
}

function renderInstances() {
  const container = byId('instances-body');
  const snapshot = JSON.stringify(state.instances);
  if (container.dataset.snapshot === snapshot) return;
  container.replaceChildren();
  container.dataset.snapshot = snapshot;
  if (!state.instances.length) {
    container.append(element('p', 'empty', '还没有代理实例。点击“添加实例”开始。'));
    return;
  }
  for (const instance of state.instances) {
    const running = instance.status === 'running';
    const atrust = instance.kind === 'atrust';
    const kind = atrust ? 'aTrust' : 'EasyConnect';
    const row = element('article', 'instance-row');

    const identity = element('div', 'instance-identity');
    const icon = element('span', `client-icon${atrust ? ' atrust' : ''}`, atrust ? 'aT' : 'EC');
    icon.setAttribute('aria-hidden', 'true');
    const name = element('div');
    name.append(element('strong', 'instance-name', instance.name || instance.id), element('span', 'instance-kind', kind));
    identity.append(icon, name);

    const connection = element('div', 'instance-gateway');
    connection.append(element('code', '', instance.gateway || '未设置登录地址'));
    if (instance.socksPort) connection.append(element('span', 'instance-port', `SOCKS5 · 127.0.0.1:${instance.socksPort}`));

    const badges = element('div', 'instance-status');
    const serviceStatus = running ? '运行中' : instance.status === 'absent' ? '待启动' : instance.status === 'stopped' ? '已停止' : '状态未知';
    badges.append(instancePill(serviceStatus, running ? 'good' : ''));
    if (running) {
      const login = instance.loginStatus;
      badges.append(instancePill(login === 'connected' ? '隧道已连接' : login === 'disconnected' ? '未连通隧道' : '认证状态未知', login === 'connected' ? 'good' : 'wait'));
    }

    const actions = element('div', 'instance-actions');
    const desktopAction = running
      ? button(instance.hasDesktop ? '登录桌面' : '恢复桌面', 'button small secondary', () => openDesktop(instance))
      : button('启动', 'button small secondary', () => performAction(instance, 'start', '已启动'));
    desktopAction.dataset.operation = 'true';
    actions.append(desktopAction);

    const more = element('select', 'action-select');
    more.dataset.operation = 'true';
    more.setAttribute('aria-label', `${instance.name || instance.id} 的更多操作`);
    const options = [['', '更多'], ...(running ? [
      ['slim', '关闭 Chromium'],
      ...(instance.hasDesktop && instance.loginStatus === 'connected' ? [['headless', '切换后台模式']] : []),
      ['stop', '停止实例'],
    ] : []), ['remove', '移除实例']];
    for (const [key, label] of options) {
      const option = element('option', '', label);
      option.value = key;
      more.append(option);
    }
    more.addEventListener('change', () => {
      const action = more.value;
      more.value = '';
      if (action === 'remove') confirmRemove(instance);
      else if (action) performAction(instance, action, { stop: '已停止', slim: '已关闭 Chromium', headless: '已切换后台模式' }[action]);
    });
    actions.append(more);
    row.append(identity, connection, badges, actions);
    container.append(row);
  }
}

async function performAction(instance, action, success) {
  try {
    await mutate(instancePath(instance.id, '/actions'), { method: 'POST', data: { action } });
    setMessage('notice', `${instance.name || instance.id} ${success}。`, true);
  } catch (error) {
    setMessage('notice', error.message);
  }
}

function beginDraft() {
  if (!draft) {
    draft = state.rules.map((rule) => ({ ...rule }));
    draftBase = JSON.stringify(state.rules);
  }
}

function hasRuleConflict() {
  return Boolean(draft && draftBase !== JSON.stringify(state.rules));
}

function editRule(index, field, value) {
  beginDraft();
  draft[index][field] = value;
  setMessage('rules-error', '');
  renderControls();
}

function renderRules() {
  const body = byId('rules-body');
  body.replaceChildren();
  const rules = draft || state.rules;
  if (!rules.length) {
    const cell = element('td', 'empty', '没有 IP 分流规则。');
    cell.colSpan = 4;
    const row = element('tr');
    row.append(cell);
    body.append(row);
    return;
  }
  for (const [index, rule] of rules.entries()) {
    const row = element('tr');
    const position = element('td', 'rule-position', `${index + 1}`);
    const destination = element('td');
    const cidr = element('input');
    cidr.value = rule.cidr;
    cidr.placeholder = '192.0.2.0/24';
    cidr.setAttribute('aria-label', `规则 ${index + 1} 的目标 IP 或网段`);
    cidr.required = true;
    cidr.maxLength = 64;
    cidr.autocomplete = 'off';
    cidr.spellcheck = false;
    cidr.addEventListener('input', () => editRule(index, 'cidr', cidr.value));
    destination.append(cidr);

    const proxy = element('td');
    const select = element('select', 'destination-proxy');
    select.setAttribute('aria-label', `规则 ${index + 1} 的代理实例`);
    for (const instance of state.instances) {
      const option = element('option', '', instance.name || instance.id);
      option.value = instance.id;
      select.append(option);
    }
    if (rule.instance && !state.instances.some((instance) => instance.id === rule.instance)) {
      const missing = element('option', '', `${rule.instance}（实例不存在）`);
      missing.value = rule.instance;
      select.append(missing);
    }
    select.value = rule.instance;
    select.addEventListener('change', () => editRule(index, 'instance', select.value));
    proxy.append(select);

    const operations = element('td');
    const remove = button('×', 'icon-button remove', () => {
      beginDraft();
      draft.splice(index, 1);
      setMessage('rules-error', '');
      renderRules();
      renderControls();
    });
    remove.title = '删除规则';
    remove.setAttribute('aria-label', `删除规则 ${index + 1}`);
    operations.append(remove);
    row.append(position, destination, proxy, operations);
    body.append(row);
  }
}

function confirmRemove(instance) {
  pendingRemove = instance;
  byId('remove-description').textContent = `停止并移除 ${instance.name || instance.id}。实例的数据卷将保留。`;
  const count = state.rules.filter((rule) => rule.instance === instance.id).length;
  byId('remove-routes').textContent = count ? `同时删除 ${count} 条指向此实例的分流规则。` : '';
  setMessage('remove-error', '');
  byId('remove-dialog').showModal();
}

async function openDesktop(instance) {
  const dialog = byId('desktop-dialog');
  const session = ++desktopSession;
  desktopInstance = instance;
  byId('desktop-heading').textContent = `${instance.name || instance.id} · 登录桌面`;
  byId('desktop-gateway').textContent = instance.gateway || '';
  byId('desktop-tools').hidden = true;
  byId('desktop-frame').hidden = true;
  byId('desktop-password').textContent = '••••••••';
  byId('show-password').textContent = '显示';
  byId('copy-password').textContent = '复制';
  setMessage('desktop-message', '正在打开登录桌面…');
  dialog.showModal();
  try {
    if (!instance.hasDesktop) {
      await mutate(instancePath(instance.id, '/actions'), {
        method: 'POST', data: { action: 'desktop' },
      });
    }
    if (session !== desktopSession) return;
    const result = await api(instancePath(instance.id, '/desktop'), { method: 'POST' });
    if (session !== desktopSession) return;
    const url = new URL(result.url);
    if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
      throw new Error('后台返回了无效的本机桌面地址。');
    }
    const frameUrl = new URL(result.frameUrl || url);
    if (frameUrl.origin !== url.origin) throw new Error('后台返回了无效的内嵌桌面地址。');
    desktopPassword = result.password || '';
    byId('desktop-password-tools').hidden = !desktopPassword;
    byId('desktop-link').href = url.href;
    byId('desktop-tools').hidden = false;
    const frame = byId('desktop-frame');
    if (!result.frameUrl) frame.setAttribute('allow', "clipboard-read 'src'; clipboard-write 'src'");
    frame.src = frameUrl.href;
    frame.hidden = false;
    const pasteHint = result.frameUrl ? '点进远程输入框后，可按 ⌘V 粘贴本机文字。' : '';
    setMessage('desktop-message', result.dnsWarning ? `网关 DNS 例外同步失败。${result.dnsWarning} ${pasteHint}`.trim() : pasteHint);
  } catch (error) {
    if (session === desktopSession) setMessage('desktop-message', error.message);
  }
}

byId('refresh-button').addEventListener('click', () => refresh());
byId('add-subscription').addEventListener('click', () => {
  byId('subscription-form').reset();
  setMessage('subscription-error', '');
  byId('subscription-dialog').showModal();
});
byId('subscription-dialog').addEventListener('close', () => byId('subscription-form').reset());
byId('subscription-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.currentTarget));
  data.name = data.name.trim();
  data.url = data.url.trim();
  setMessage('subscription-error', '');
  try {
    const url = new URL(data.url);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw new Error();
  } catch {
    setMessage('subscription-error', '请输入有效的 HTTP 或 HTTPS 订阅链接。');
    return;
  }
  const submit = event.submitter;
  submit.disabled = true;
  submit.textContent = '正在导入…';
  try {
    await mutate('/api/subscriptions', { method: 'POST', data });
    byId('subscription-dialog').close();
    setMessage('notice', `${data.name} 已导入。`, true);
  } catch (error) {
    setMessage('subscription-error', error.message);
  } finally {
    submit.disabled = false;
    submit.textContent = '导入';
  }
});
byId('remove-subscription-dialog').addEventListener('close', () => { pendingSubscriptionRemove = null; });
byId('remove-subscription-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!pendingSubscriptionRemove) return;
  const { id, name } = pendingSubscriptionRemove;
  const submit = event.submitter;
  submit.disabled = true;
  setMessage('remove-subscription-error', '');
  try {
    await mutate(`/api/subscriptions/${encodeURIComponent(id)}`, { method: 'DELETE' });
    byId('remove-subscription-dialog').close();
    setMessage('notice', `${name || id} 已移除。`, true);
  } catch (error) {
    setMessage('remove-subscription-error', error.message);
  } finally {
    submit.disabled = false;
  }
});
byId('subscription-default').addEventListener('change', () => {
  const value = byId('subscription-default').value;
  pendingDefaultSubscription = value !== (state.defaultSubscription || 'direct') ? value : null;
  setMessage('subscription-default-feedback', '');
  renderControls();
});
byId('subscription-default-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (busy || byId('save-subscription-default').disabled) return;
  const id = pendingDefaultSubscription;
  setMessage('subscription-default-feedback', '');
  try {
    await mutate('/api/subscriptions/default', { method: 'PUT', data: { id } });
    if ((state.defaultSubscription || 'direct') !== id) throw new Error('后台未确认所选默认出口，请刷新后重试。');
    setMessage('subscription-default-feedback', `已应用 ${subscriptionLabel(id)}。`, true);
  } catch (error) {
    setMessage('subscription-default-feedback', error.message);
  }
});
byId('add-instance').addEventListener('click', () => {
  byId('add-form').reset();
  setMessage('add-error', '');
  byId('add-dialog').showModal();
});
byId('add-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  setMessage('add-error', '');
  const submit = event.submitter;
  const data = Object.fromEntries(new FormData(event.currentTarget));
  data.name = data.name.trim();
  data.gateway = data.gateway.trim();
  submit.disabled = true;
  submit.textContent = '正在启动…';
  try {
    await mutate('/api/instances', { method: 'POST', data });
    byId('add-dialog').close();
    setMessage('notice', `${data.name} 已添加，可以打开登录桌面进行认证。`, true);
  } catch (error) {
    setMessage('add-error', error.message);
  } finally {
    submit.disabled = false;
    submit.textContent = '添加并启动';
  }
});
byId('remove-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!pendingRemove) return;
  const instance = pendingRemove;
  const submit = event.submitter;
  submit.disabled = true;
  setMessage('remove-error', '');
  try {
    await mutate(instancePath(instance.id), { method: 'DELETE' });
    byId('remove-dialog').close();
    setMessage('notice', `${instance.name || instance.id} 已移除。`, true);
  } catch (error) {
    setMessage('remove-error', error.message);
  } finally {
    submit.disabled = false;
  }
});
byId('add-rule').addEventListener('click', () => {
  beginDraft();
  draft.push({ cidr: '', instance: state.instances[0].id });
  renderRules();
  renderControls();
  byId('rules-body').lastElementChild?.querySelector('input')?.focus();
});
byId('discard-rules').addEventListener('click', () => {
  draft = null;
  setMessage('rules-error', '');
  renderRules();
  renderControls();
});
byId('rules-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!loaded || busy || hasRuleConflict()) return;
  setMessage('rules-error', '');
  const rules = (draft || state.rules).map((rule) => ({ cidr: rule.cidr.trim(), instance: rule.instance }));
  try {
    await mutate('/api/rules', { method: 'PUT', data: { rules } });
    draft = null;
    renderRules();
    renderControls();
    setMessage('notice', '分流规则已保存。', true);
  } catch (error) {
    setMessage('rules-error', error.message);
  }
});
for (const close of document.querySelectorAll('[data-close]')) {
  close.addEventListener('click', () => byId(close.dataset.close).close());
}
byId('desktop-dialog').addEventListener('close', () => {
  desktopSession += 1;
  desktopInstance = null;
  desktopPassword = '';
  byId('desktop-password').textContent = '••••••••';
  const frame = byId('desktop-frame');
  frame.removeAttribute('src');
  frame.removeAttribute('allow');
  byId('desktop-link').removeAttribute('href');
  refresh({ silent: true });
});
byId('launch-browser').addEventListener('click', async () => {
  if (!desktopInstance) return;
  const session = desktopSession;
  try {
    await mutate(instancePath(desktopInstance.id, '/actions'), { method: 'POST', data: { action: 'browser' } });
    if (session === desktopSession) setMessage('desktop-message', '已在容器桌面中启动登录浏览器。', true);
  } catch (error) {
    if (session === desktopSession) setMessage('desktop-message', error.message);
  }
});
byId('show-password').addEventListener('click', () => {
  const node = byId('desktop-password');
  const reveal = node.textContent !== desktopPassword;
  node.textContent = reveal ? desktopPassword : '••••••••';
  byId('show-password').textContent = reveal ? '隐藏' : '显示';
});
byId('copy-password').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(desktopPassword);
    byId('copy-password').textContent = '已复制';
  } catch {
    byId('desktop-password').textContent = desktopPassword;
    byId('show-password').textContent = '隐藏';
  }
});
window.addEventListener('beforeunload', (event) => {
  if (draft) event.preventDefault();
});

refresh();
setInterval(() => {
  if (!document.hidden) refresh({ silent: true });
}, 12000);
