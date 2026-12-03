const { execFile } = require("node:child_process");
const { readdir, stat } = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { promisify } = require("node:util");
const vscode = require("vscode");

const exec = promisify(execFile);
const helper = path.join(__dirname, "setup-t3-workspace.sh");

async function foldersIn(parent) {
    const entries = await readdir(parent, { withFileTypes: true });
    return entries.filter(entry => entry.isDirectory())
        .map(entry => entry.name)
        .sort((left, right) => left.localeCompare(right));
}

async function pickProjects() {
    const workspaces = vscode.workspace.workspaceFolders ?? [];
    const choices = workspaces.map(({ name, uri }) => ({
        label: name, description: uri.fsPath, folder: uri.fsPath,
    }));
    const override = process.env.JATTS_DIR;
    const shortcuts = override
        ? [path.resolve(override.replace(/^~(?=\/|$)/, os.homedir()))]
        : [...workspaces.map(({ uri }) => path.join(uri.fsPath, "jatts")), path.join(os.homedir(), "jatts")];
    for (const folder of new Set(shortcuts)) {
        const info = await stat(folder).catch(error => {
            if (!["ENOENT", "ENOTDIR", "EACCES", "EPERM"].includes(error.code)) throw error;
        });
        if (info?.isDirectory()) {
            choices.push({ label: "JATT folders", description: folder, folder });
        }
    }
    const browse = { label: "$(folder-opened) Browse for a directory" };
    const selection = await vscode.window.showQuickPick([...choices, browse], { title: "Add T3 projects" });
    if (!selection) return undefined;
    let folder = selection.folder;
    if (!folder) {
        const picked = await vscode.window.showOpenDialog({
            defaultUri: workspaces[0]?.uri,
            canSelectFiles: false,
            canSelectFolders: true,
            openLabel: "Browse this directory",
        });
        if (!picked?.length) return undefined;
        folder = picked[0].fsPath;
    }
    const root = folder;
    while (true) {
        const children = (await foldersIn(folder))
            .map(label => ({ label, folder: path.join(folder, label), description: "Open folder" }));
        const title = folder;
        const choices = [{ label: "$(add) Add this directory", action: "add" }];
        if (children.length) {
            choices.push({ label: "$(checklist) Select multiple subfolders", action: "multiple" });
        }
        if (folder !== root) {
            choices.push({ label: "$(arrow-up) Go up one level", folder: path.dirname(folder) });
        }
        const choice = await vscode.window.showQuickPick([...choices, ...children], {
            title,
            placeHolder: "Add this directory or open a subfolder",
        });
        if (!choice) return undefined;
        if (choice.action === "add") return [folder];
        if (choice.action === "multiple") {
            const checked = await vscode.window.showQuickPick(
                children.map(({ label, folder }) => ({ label, folder })),
                { canPickMany: true, title, placeHolder: "Check folders, then press Enter" },
            );
            if (checked) return checked.map(item => item.folder);
        } else {
            folder = choice.folder;
        }
    }
}

async function showPairingToken() {
    let pairing;
    try {
        const { stdout } = await exec("/bin/bash", [helper, "pair"]);
        pairing = JSON.parse(stdout);
        if (typeof pairing.credential !== "string" || !/^[!-~]+$/.test(pairing.credential) ||
            typeof pairing.expiresAt !== "string" || !Number.isFinite(Date.parse(pairing.expiresAt))) {
            throw new Error("Invalid pairing response");
        }
    } catch {
        await vscode.window.showErrorMessage("T3 could not create a pairing token.");
        return;
    }

    const { credential, expiresAt } = pairing;
    let clipboardStatus = "Copied to clipboard.";
    try {
        await vscode.env.clipboard.writeText(credential);
    } catch {
        clipboardStatus = "Clipboard copy failed. You can select the token in the next field.";
    }
    await vscode.window.showInputBox({
        title: "One-time T3 pairing token",
        prompt: `Expires ${expiresAt}. ${clipboardStatus}`,
        value: credential,
        ignoreFocusOut: true,
    });
}

async function addProjects() {
    const projects = await pickProjects();
    if (!projects?.length) return;
    await vscode.window.withProgress({
        location: vscode.ProgressLocation.Notification,
        title: "Adding T3 projects",
    }, async () => {
        await exec("/bin/bash", [helper, "add", ...projects]);
        void vscode.window.showInformationMessage(
            projects.length === 1 ? "T3 project is ready." : `${projects.length} T3 projects are ready.`,
        );
    });
}

async function applyTheme() {
    await vscode.window.withProgress({
        location: vscode.ProgressLocation.Notification,
        title: "Applying Gainwell Nightly",
    }, () => exec("/bin/bash", [helper, "theme"]));
    void vscode.window.showInformationMessage("Gainwell Nightly is active.");
}

function activate(context) {
    const commands = [
        ["workJatt.addProjects", addProjects],
        ["workJatt.createPairingToken", showPairingToken],
        ["workJatt.applyTheme", applyTheme],
    ];
    for (const [command, run] of commands) {
        let running = false;
        context.subscriptions.push(vscode.commands.registerCommand(command, async () => {
            if (running) return;
            running = true;
            try {
                try {
                    await exec("/bin/bash", [helper, "status"]);
                } catch {
                    void vscode.window.showErrorMessage("Start the T3 user service first.");
                    return;
                }
                await run();
            } catch (error) {
                void vscode.window.showErrorMessage(`T3: ${error.stderr?.trim() || error.message}`);
            } finally {
                running = false;
            }
        }));
    }
}

module.exports = { activate };
