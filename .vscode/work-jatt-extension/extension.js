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

async function pickProjects(root, fullSetup) {
    const folderNames = await foldersIn(root);
    if (!folderNames.length) {
        void vscode.window.showInformationMessage(`No folders found in ${root}.`);
        return [];
    }
    const choices = folderNames.map(label => ({ label, folder: path.join(root, label) }));
    if (fullSetup) {
        choices.push({ label: "Skip adding projects", description: "Continue with theme and pairing" });
    }
    const selection = await vscode.window.showQuickPick(choices, {
        title: "Select a JATT folder",
        placeHolder: root,
    });
    if (!selection) return undefined;
    if (!selection.folder) return [];

    let folder = selection.folder;
    while (true) {
        const children = (await foldersIn(folder))
            .map(label => ({ label, folder: path.join(folder, label), description: "Open folder" }));
        const title = path.relative(root, folder);
        const choices = [{ label: "$(add) Add this directory", action: "add" }];
        if (children.length) {
            choices.push({ label: "$(checklist) Select multiple subfolders", action: "multiple" });
        }
        if (folder !== selection.folder) {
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

async function runSetup(fullSetup) {
    const override = process.env.JATTS_DIR;
    const candidates = override
        ? [path.resolve(override.replace(/^~(?=\/|$)/, os.homedir()))]
        : [path.join(os.homedir(), "jatts"), ...(
            vscode.workspace.workspaceFolders ?? []
        ).map(folder => path.join(folder.uri.fsPath, "jatts"))];
    let root;
    for (const candidate of candidates) {
        try {
            if ((await stat(candidate)).isDirectory()) {
                root = candidate;
                break;
            }
        } catch (error) {
            if (error.code !== "ENOENT" && error.code !== "ENOTDIR") throw error;
        }
    }
    if (!root) {
        void vscode.window.showWarningMessage(`No JATT folder found. Checked ${candidates.join(", ")}.`);
        return;
    }

    const projects = await pickProjects(root, fullSetup);
    if (projects === undefined || (!fullSetup && !projects.length)) return;

    try {
        await exec("/bin/bash", [helper, "status"]);
    } catch {
        await vscode.window.showErrorMessage("Run the T3: Install and start service task first.");
        return;
    }

    await vscode.window.withProgress({
        location: vscode.ProgressLocation.Notification,
        title: fullSetup ? "Setting up Work JATT" : "Adding T3 projects",
    }, async () => {
        if (projects.length) {
            try {
                await exec("/bin/bash", [helper, "add", ...projects]);
                void vscode.window.showInformationMessage(
                    projects.length === 1 ? "T3 project is ready." : `${projects.length} T3 projects are ready.`,
                );
            } catch (error) {
                void vscode.window.showErrorMessage(
                    `Some T3 projects could not be added. ${error.stderr?.trim() || error.message}`,
                );
            }
        }
        if (fullSetup) {
            try {
                await exec("/bin/bash", [helper, "theme"]);
            } catch {
                void vscode.window.showWarningMessage(
                    "Could not activate Gainwell Nightly. Check that GitHub CLI can access jyorko/t3-gainwell-theme.",
                );
            }
        }
    });
    if (fullSetup) await showPairingToken();
}

function activate(context) {
    let running = false;
    for (const [command, fullSetup] of [["workJatt.setupT3", true], ["workJatt.addProjects", false]]) {
        context.subscriptions.push(vscode.commands.registerCommand(command, async () => {
            if (running) return;
            running = true;
            try {
                await runSetup(fullSetup);
            } catch (error) {
                await vscode.window.showErrorMessage(`Work JATT setup failed. ${error.message}`);
            } finally {
                running = false;
            }
        }));
    }
}

module.exports = { activate };
