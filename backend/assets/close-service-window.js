// macOS Terminal may keep the window open after a double-clicked .command exits.
function run([tty, marker]) {
    const terminal = Application("Terminal");
    if (!terminal.running()) return;
    const owner = terminal.windows().find(window =>
        window.tabs().some(tab => tab.tty() === tty && tab.contents().includes(marker))
    );
    if (!owner) return;
    const windowId = owner.id();
    for (let attempt = 0; attempt < 30; attempt++) {
        const window = terminal.windows.byId(windowId);
        if (!window.exists()) return;
        const tabs = window.tabs();
        if (tabs.length !== 1) return;
        const tab = tabs[0];
        if (tab.tty() !== tty || !tab.contents().includes(marker)) return;
        if (!tab.busy() && tab.processes().length === 0) {
            window.close();
            return;
        }
        delay(0.25);
    }
}
