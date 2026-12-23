const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('baton', {
  onState: (fn) => ipcRenderer.on('state', (_e, s) => fn(s)),
  onVoice: (fn) => ipcRenderer.on('voice', (_e, levels) => fn(levels)),
  onCursor: (fn) => ipcRenderer.on('cursor', (_e, c) => fn(c)),
  // The icon at the top can be dragged. The page says where its grab handle is (so the window
  // takes clicks only there) and where the user dropped it (so every display and the next run agree).
  onDockPos: (fn) => ipcRenderer.on('dock-pos', (_e, p) => fn(p)),
  setDockPos: (pos) => ipcRenderer.send('dock-pos', pos),
  // Every spot that may be clicked, as a list of rectangles.
  handles: (rects) => ipcRenderer.send('handles', rects),
  // What was clicked: "card" (its X) or "timer" (one that is ringing).
  click: (what) => ipcRenderer.send('overlay-click', what),
});
