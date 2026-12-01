(() => {
  const format = 'beibei-studio-chat-backup';
  const backupVersion = 1;
  const exportButton = document.createElement('button');
  const importButton = document.createElement('button');
  const file = document.createElement('input');

  exportButton.id = 'exportChats';
  importButton.id = 'importChats';
  for (const button of [exportButton, importButton]) {
    button.type = 'button';
    button.className = 'btn btn-sm';
  }
  exportButton.textContent = '导出聊天';
  importButton.textContent = '导入聊天';
  file.type = 'file';
  file.accept = '.json,application/json';
  file.hidden = true;
  $('saveDefaultsBtn').after(exportButton, importButton, file);

  function assetUrl(value) {
    if (typeof value !== 'string' || !value.startsWith('/')) return '';
    const url = new URL(value, location.origin);
    if (url.origin !== location.origin || !/^\/(?:uploads\/|output\/imagegen\/|api\/(?:role-image|scene-frame)(?:\/|$))/.test(url.pathname)) return '';
    return url.pathname + url.search;
  }

  function imageResult(item) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return undefined;
    const result = {...item, imageUrl:assetUrl(item.imageUrl)};
    if (Array.isArray(item.results)) result.results = item.results.map(imageResult).filter(Boolean);
    if (Array.isArray(item.sceneFrames)) result.sceneFrames = item.sceneFrames.map(imageResult).filter(Boolean);
    return result;
  }

  function attachment(item) {
    return item && typeof item === 'object' && typeof item.name === 'string'
      ? {...item, url:assetUrl(item.url)} : null;
  }

  function importedChat(row) {
    if (!row || typeof row.id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(row.id) ||
        !['character', 'scene', 'free'].includes(row.mode || 'character') ||
        typeof row.title !== 'string' || !Array.isArray(row.messages) || !Array.isArray(row.refs)) {
      throw new Error('备份中有格式无效的聊天');
    }
    const prior = image => image && typeof image === 'object' && assetUrl(image.url)
      ? {...image, url:assetUrl(image.url)} : undefined;
    const draft = row.draft && typeof row.draft === 'object' ? {...row.draft} : {};
    if (draft.revisionUrl) draft.revisionUrl = assetUrl(draft.revisionUrl);
    if (draft.revisionSelection) draft.revisionSelection = prior(draft.revisionSelection);
    const messages = row.messages.map((message, index) => {
      if (!message || !['user', 'assistant'].includes(message.role))
        throw new Error('备份中有格式无效的消息');
      return {...message, messageId:message.messageId || row.id + ':' + index,
        text:typeof message.text === 'string' ? message.text : '',
        refs:Array.isArray(message.refs) ? message.refs.map(attachment).filter(Boolean) : [],
        result:imageResult(message.result),
        partialResults:Array.isArray(message.partialResults) ? message.partialResults.map(imageResult).filter(Boolean) : undefined};
    });
    return {id:row.id, title:row.title, mode:row.mode || 'character',
      created:Number.isFinite(row.created) ? row.created : Date.now(), draft, messages,
      refs:row.refs.map(attachment).filter(Boolean), lastImage:prior(row.lastImage),
      deleteRequested:row.deleteRequested === true};
  }

  exportButton.onclick = async () => {
    try {
      if (!repository.db) throw new Error('聊天记录尚未加载');
      const chats = await repository.list();
      const blob = new Blob([JSON.stringify({format, version:backupVersion, chats}, null, 2)], {type:'application/json'});
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = '北北工作室-聊天-' + new Date().toISOString().slice(0, 10) + '.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      toast('导出失败：' + error.message);
    }
  };

  importButton.onclick = () => file.click();
  file.onchange = async () => {
    const selected = file.files?.[0];
    if (!selected) return;
    file.value = '';
    try {
      if (!repository.db) throw new Error('聊天记录尚未加载');
      const data = JSON.parse(await selected.text());
      if (data?.format !== format || data.version !== backupVersion || !Array.isArray(data.chats))
        throw new Error('请选择北北工作室导出的聊天备份');
      const rows = [...new Map(data.chats.map(importedChat).map(row => [row.id, row])).values()];
      let inserted = 0;
      await repository.queue;
      await repository.transaction('readwrite', store => {
        for (const row of rows) {
          const query = store.get(row.id);
          query.onsuccess = () => {
            if (!query.result) {
              store.add(row);
              inserted++;
            }
          };
        }
      });
      await syncChats();
      chatUpdates?.postMessage({type:'history-import'});
      toast('已导入 ' + inserted + ' 个聊天' + (rows.length > inserted ? '，已跳过本机已有记录' : ''));
    } catch (error) {
      toast('导入失败：' + error.message);
    }
  };
})();
