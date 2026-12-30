import SwiftUI
import SecretaryCore
#if os(iOS)
import VisionKit
#endif

/// 配对页，从手写页、设置页上点开；不配对也能接着写、接着录。
struct PairingSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            PairingView()
                .navigationTitle("配对")
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("关上") { dismiss() } }
                }
        }
        #if os(macOS)
        .frame(width: 520, height: 460)
        #endif
        .environment(\.locale, Fmt.locale)
    }
}

/// 配对。存着的钥匙读不出来时（不是没配对）说清楚，等它自己读出来；一直读不出来才由你自己点“重新配对”。
/// Mac 版点一下：跟同一台 Mac 上的后台要一份配对的内容，马上用掉。iPhone 扫 Mac 上的二维码；不支持手输配对码（带不了 Mac 的公钥）。
struct PairingView: View {
    @Environment(AppModel.self) private var model
    #if os(iOS)
    @State private var scanning = false
    #endif
    @State private var working = false
    @State private var failure: (any Error)?

    var body: some View {
        ScrollView {
            VStack(spacing: 18) {
                Image(systemName: "lock.laptopcomputer")
                    .font(.system(size: 54))
                    .foregroundStyle(.tint)
                    .padding(.top, 48)
                if let problem = model.keysProblem {
                    unreadable(problem)
                } else {
                    start
                }
                if working {
                    ProgressView("正在配对…")
                }
                if let failure {
                    PairFailure(error: failure)
                }
                #if os(iOS)
                if model.keysProblem == nil {
                    Text("配好以后，App 只认这台 Mac 的公钥。二维码 15 分钟内有效，只能用一次。")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
                #endif
            }
            .multilineTextAlignment(.center)
            .padding(24)
            .frame(maxWidth: 600)
            .frame(maxWidth: .infinity)
        }
        #if os(iOS)
        .sheet(isPresented: $scanning) {
            QRScannerSheet { code in
                scanning = false
                pair { try await model.pair(line: code) }
            }
        }
        #endif
    }

    /// 没配对。
    @ViewBuilder private var start: some View {
        #if os(iOS)
        Text("和家里的 Mac 配对").font(.title2.bold())
        Text("在 Mac 上打开“秘书”，设置里点“添加 iPhone”，再用这台 iPhone 扫它显示的二维码。")
        Button { scanning = true } label: {
            Label("扫描二维码", systemImage: "qrcode.viewfinder").frame(maxWidth: .infinity)
        }
        .buttonStyle(.borderedProminent)
        .controlSize(.large)
        .disabled(working)
        #else
        Text("和秘书后台配对").font(.title2.bold())
        Text("后台就在这台 Mac 上，点一下就配好。")
        Button("配对") { pair { try await model.pairHere() } }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .keyboardShortcut(.defaultAction)
            .disabled(working)
        #endif
    }

    /// 配过对，钥匙这时读不出来。
    @ViewBuilder private func unreadable(_ problem: KeysProblem) -> some View {
        Text("配对的钥匙现在读不出来").font(.title2.bold())
        Text("原因：\(problem.text)。")
        Text("不是没配对，存着的没有动。能读了会自己接着用。")
        if model.keysStuck {
            Text("一直这样，就重新配对：读不出来的那份改名留在这台设备上，不删；没送的记录、录音也都留着，配好以后接着送。")
            Button("重新配对", action: repair)
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(working)
        }
    }

    /// 他点了“重新配对”：再读一次，真的读不出来才把那份挪开，接着照没配对的走。
    private func repair() {
        guard !working else { return }
        working = true
        failure = nil
        Task {
            do {
                try await model.setKeysAside()
                working = false
                guard !model.isPaired else { return }       // 这一次读出来了
                #if os(iOS)
                scanning = true
                #else
                pair { try await model.pairHere() }
                #endif
            } catch {
                failure = error
                working = false
            }
        }
    }

    private func pair(_ how: @escaping @MainActor () async throws -> Void) {
        guard !working else { return }      // 一行配对只能用一次，同时配两遍会有一遍失败
        working = true
        failure = nil
        Task {
            do {
                try await how()
            } catch {
                failure = error
            }
            working = false
        }
    }
}

/// 没配成的原因。后台没在跑的，再给一行能照做的命令。
struct PairFailure: View {
    let error: any Error

    var body: some View {
        Label(SecretaryError.message(error), systemImage: "exclamationmark.triangle.fill").foregroundStyle(.red)
        if error as? SecretaryError == .backendDown {
            Text("在终端里运行下面这一行启动它，再试一次。")
            Text(verbatim: "launchctl kickstart -k gui/$(id -u)/local-helper.secretary")
                .font(.callout.monospaced())
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(.fill.tertiary, in: RoundedRectangle(cornerRadius: 8))
                .textSelection(.enabled)
        }
    }
}

#if os(iOS)
/// 系统自带的扫码（VisionKit）。模拟器、没有摄像头或没允许相机时扫不了。
struct QRScannerSheet: View {
    let onCode: @MainActor (String) -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Group {
                if DataScannerViewController.isSupported && DataScannerViewController.isAvailable {
                    QRScanner(onCode: onCode).ignoresSafeArea()
                } else {
                    ContentUnavailableView("这台设备扫不了码", systemImage: "camera.metering.unknown",
                                           description: Text("要用有摄像头的 iPhone，并允许秘书使用相机。"))
                }
            }
            .navigationTitle("扫描配对二维码")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
            }
        }
    }
}

struct QRScanner: UIViewControllerRepresentable {
    let onCode: @MainActor (String) -> Void

    func makeUIViewController(context: Context) -> DataScannerViewController {
        let scanner = DataScannerViewController(recognizedDataTypes: [.barcode(symbologies: [.qr])],
                                                qualityLevel: .balanced, isHighlightingEnabled: true)
        scanner.delegate = context.coordinator
        return scanner
    }

    func updateUIViewController(_ scanner: DataScannerViewController, context: Context) {
        if !scanner.isScanning {
            try? scanner.startScanning()
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(onCode: onCode) }

    @MainActor
    final class Coordinator: NSObject, DataScannerViewControllerDelegate {
        let onCode: @MainActor (String) -> Void
        var found = false

        init(onCode: @escaping @MainActor (String) -> Void) {
            self.onCode = onCode
        }

        func dataScanner(_ dataScanner: DataScannerViewController, didAdd addedItems: [RecognizedItem],
                         allItems: [RecognizedItem]) {
            for case .barcode(let code) in addedItems {
                guard !found, let payload = code.payloadStringValue else { continue }
                found = true
                onCode(payload)
            }
        }
    }
}
#endif
