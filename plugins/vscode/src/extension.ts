import { randomBytes } from "crypto";
import * as vscode from "vscode";
import * as cp from "child_process";
import { createInterface } from "readline";
import { DeepCoderClient } from "./client";
import { ChatPanelProvider } from "./chatPanel";
import { StatusBar } from "./statusBar";

const token = randomBytes(32).toString("hex");
let client: DeepCoderClient;
let statusBar: StatusBar;
let chatProvider: ChatPanelProvider;
let serverProcess: cp.ChildProcess | null = null;

export function activate(context: vscode.ExtensionContext): void {
  const config = vscode.workspace.getConfiguration("deep-coder");
  const port = config.get<number>("serverPort", 9120);

  const autoStart = config.get<boolean>("autoStartServer", true);
  client = new DeepCoderClient("127.0.0.1", port,
    autoStart ? token : process.env.DEEP_CODER_SERVER_TOKEN || token);
  statusBar = new StatusBar(client);
  chatProvider = new ChatPanelProvider(context.extensionUri, client);

  context.subscriptions.push(statusBar);
  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider(
      ChatPanelProvider.viewType,
      chatProvider, {webviewOptions:{retainContextWhenHidden:true}}
    )
  );

  // Commands
  context.subscriptions.push(
    vscode.commands.registerCommand("deep-coder.startServer", () => {
      startServer(config);
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("deep-coder.stopServer", () => {
      stopServer();
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("deep-coder.review", async () => {
      await vscode.commands.executeCommand("deep-coder.chat.focus");
      client.sendCommand("/review");
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("deep-coder.explain", async () => {
      const editor = vscode.window.activeTextEditor;
      if (!editor) {
        vscode.window.showWarningMessage("请先打开文件。");
        return;
      }
      const selection = editor.document.getText(editor.selection);
      if (!selection) {
        vscode.window.showWarningMessage("请先选中代码。");
        return;
      }
      const file = editor.document.fileName;
      await vscode.commands.executeCommand("deep-coder.chat.focus");
      client.sendChat(
        `用简体中文解释这段代码，文件 ${file}:\n\`\`\`\n${selection}\n\`\`\``
      );
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("deep-coder.addContext", async (resource?: vscode.Uri) => {
      const editor = vscode.window.activeTextEditor;
      const uri = resource || editor?.document.uri;
      const root = vscode.workspace.workspaceFolders?.[0];
      if (!uri || uri.scheme !== "file" || !root ||
          vscode.workspace.getWorkspaceFolder(uri)?.uri.toString() !== root.uri.toString()) {
        vscode.window.showWarningMessage("请选择当前工作区的普通文件。");
        return;
      }
      const doc = vscode.workspace.textDocuments.find(d => d.uri.toString() === uri.toString());
      if (doc?.isDirty) {
        vscode.window.showWarningMessage("请先保存更改，上下文从磁盘读取。");
        return;
      }
      let spec = vscode.workspace.asRelativePath(uri, false);
      if (editor && editor.document.uri.toString() === uri.toString() && !editor.selection.isEmpty) {
        const {start, end} = editor.selection;
        const last = end.character === 0 ? end.line : end.line + 1;
        spec += ":" + (start.line + 1) + "-" + last;
      }
      await vscode.commands.executeCommand("deep-coder.chat.focus");
      client.sendCommand("/context add " + spec);
    })
  );

  if (autoStart) {
    startServer(config);
  } else if (process.env.DEEP_CODER_SERVER_TOKEN) {
    client.connect();
  }
}

function startServer(
  config: vscode.WorkspaceConfiguration
): void {
  if (serverProcess) {
    vscode.window.showInformationMessage("Deep Coder 服务已启动。");
    return;
  }

  const pythonPath = config.get<string>("pythonPath", "deep-coder");
  const port = config.get<number>("serverPort", 9120);
  const cwd = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;

  if (!cwd || !vscode.workspace.isTrusted) {
    vscode.window.showWarningMessage("请先打开受信任的项目文件夹。");
    return;
  }
  try {
    const child = cp.spawn(pythonPath, ["--serve", "--port", String(port)], {
      cwd: cwd,
      stdio: ["ignore","pipe","pipe"],
      env: {...process.env, DEEP_CODER_SERVER_TOKEN: client.token},
    });

    serverProcess = child;
    // Only send a credential after our own CLI has successfully bound the port.
    const output = createInterface({input: child.stdout});
    output.on("line", line => {
      if (serverProcess === child && line === "DEEP_CODER_READY ws://127.0.0.1:" + port + "/ws") {
        client.connect();
      }
    });
    child.on("error", (err) => {
      if (serverProcess !== child) return;
      client.disconnect();
      vscode.window.showErrorMessage(
        `无法启动 Deep Coder 服务，${err.message}. ` +
        `请检查是否安装了配套版本的 deep-coder-cli。`
      );
      serverProcess = null;
    });

    child.on("exit", (code) => {
      if (serverProcess !== child) return;
      client.disconnect();
      if (code !== 0 && code !== null) {
        vscode.window.showWarningMessage(
          `Deep Coder 服务退出，请检查端口和配置。退出码 ${code}`
        );
      }
      serverProcess = null;
    });

    serverProcess.stderr?.on("data", (data: Buffer) => {
      const text = data.toString().trim();
      if (text) {
        console.log(`[deep-coder server] ${text}`);
      }
    });

    vscode.window.showInformationMessage(
      `正在启动 Deep Coder，端口 ${port}...`
    );
  } catch (err) {
    vscode.window.showErrorMessage(`Failed to start server: ${err}`);
  }
}

function stopServer(): void {
  client.disconnect();
  if (serverProcess) {
    serverProcess.kill();
    serverProcess = null;
    vscode.window.showInformationMessage("Deep Coder 服务已关闭。");
  } else {
    vscode.window.showInformationMessage("当前没有运行中的服务。");
  }
}

export function deactivate(): void {
  client?.disconnect();
  statusBar?.dispose();
  chatProvider?.dispose();
  if (serverProcess) {
    serverProcess.kill();
    serverProcess = null;
  }
}
