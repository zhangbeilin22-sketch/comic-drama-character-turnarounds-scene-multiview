// Merge only the changes made in this tab. IndexedDB serializes the read and
// write in one transaction even when two windows save the same conversation.
function mergeChatEdits(base, local, stored) {
  const changed = (a, b) => JSON.stringify(a) !== JSON.stringify(b);
  const result = {...stored, id: local.id, draft: {...stored.draft}};
  // Once confirmed, stale writes from other windows cannot revoke the cleanup.
  if (local.deleteRequested) result.deleteRequested = true;
  for (const field of ['mode', 'title', 'lastImage', 'created']) {
    if (changed(base[field], local[field])) result[field] = local[field];
  }
  for (const [key, value] of Object.entries(local.draft)) {
    // Acknowledging one tab's submission can race with typing in another tab.
    // A real input event changes messageEdit, an automatic clear keeps it.
    if (key === 'messageInput' && value === '' && local.draft.messageEdit === base.draft?.messageEdit &&
        stored.draft?.messageEdit !== local.draft.messageEdit) continue;
    if (changed(base.draft?.[key], value)) result.draft[key] = value;
  }
  const mergeList = (key, identify) => {
    const before = new Map((base[key] || []).map(item => [identify(item), item]));
    const merged = new Map((stored[key] || []).map(item => [identify(item), item]));
    const retained = new Set();
    for (const item of local[key]) {
      const id = identify(item);
      retained.add(id);
      if (changed(before.get(id), item)) {
        // A late progress response from a second tab cannot reopen a finished job.
        const saved = merged.get(id);
        if (key === 'messages' && item.pending && saved?.jobId && saved.pending === false) continue;
        merged.set(id, item);
      }
    }
    for (const id of before.keys()) if (!retained.has(id)) merged.delete(id);
    return [...merged.values()];
  };
  result.messages = mergeList('messages', item => item.messageId);
  result.refs = mergeList('refs', item => item.id || item.path || item.url);
  return result;
}

class ChatStore {
  constructor() {
    this.saved = new Map();
    this.queue = Promise.resolve();
  }
  async open() {
    this.db = await new Promise((resolve, reject) => {
      const req = indexedDB.open('threeviews.chats', 1);
      req.onupgradeneeded = () => req.result.createObjectStore('chats', {keyPath:'id'});
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    const legacy = localStorage.getItem('threeviews.chats.v1');
    if (legacy) {
      let old;
      try { old = JSON.parse(legacy); }
      catch { toast('旧版聊天记录格式异常，已保留原记录。'); }
      if (Array.isArray(old?.chats)) {
        await this.transaction('readwrite', store => {
          old.chats.forEach((chat, index) => {
            chat.created ||= Date.now() - index;
            chat.messages ||= [];
            chat.refs ||= [];
            chat.draft ||= {};
            chat.messages.forEach((m, i) => { m.messageId ||= chat.id + ':' + i; });
            const req = store.get(chat.id);
            req.onsuccess = () => { if (!req.result) store.put(chat); };
          });
        });
        if (!sessionStorage.getItem('threeviews.active') && old.active)
          sessionStorage.setItem('threeviews.active', old.active);
        localStorage.removeItem('threeviews.chats.v1');
      }
    }
    const rows = await this.list();
    for (const row of rows) this.saved.set(row.id, structuredClone(row));
    return rows;
  }
  transaction(mode, work) {
    return new Promise((resolve, reject) => {
      const tx = this.db.transaction('chats', mode);
      const req = work(tx.objectStore('chats'));
      tx.oncomplete = () => resolve(req?.result);
      tx.onabort = () => reject(tx.error || new Error('未能保存聊天'));
      tx.onerror = () => reject(tx.error);
    });
  }
  async list() {
    await this.queue;
    const rows = await this.transaction('readonly', store => store.getAll());
    return rows.filter(c => !c.deleted).sort((a, b) => b.created - a.created);
  }
  write(chat) {
    const local = structuredClone(chat);
    const task = this.queue.then(async () => {
      const base = this.saved.get(local.id) || {};
      await this.transaction('readwrite', store => {
        const req = store.get(local.id);
        req.onsuccess = () => {
          if (!req.result?.deleted) store.put(mergeChatEdits(base, local, req.result || {}));
        };
      });
      this.saved.set(local.id, local);
    });
    this.queue = task.catch(() => {});
    return task;
  }
  async remove(id) {
    // The tombstone prevents a tab with an old pending job from resurrecting it.
    await this.queue;
    await this.transaction('readwrite', store => store.put({id, deleted:true}));
    this.saved.delete(id);
  }
}
