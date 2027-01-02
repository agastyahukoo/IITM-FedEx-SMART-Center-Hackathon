export const onMac = /mac/i.test(navigator.platform);

/** The shortcut as the person's own keyboard names it. */
export const shortcut = (key: string) => (onMac ? `⌘${key}` : `Ctrl ${key}`);

export const held = (event: KeyboardEvent) => (onMac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey) && !event.altKey && !event.shiftKey;
