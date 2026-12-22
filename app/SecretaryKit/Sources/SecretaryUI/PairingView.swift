import SwiftUI
import SecretaryCore
#if os(iOS)
import VisionKit
#endif

/// 配对：iPhone 扫 Mac 终端里的二维码；Mac 版粘贴它下面那一行文字。不支持手输配对码（带不了 Mac 的公钥）。
struct PairingView: View {
    @Environment(AppModel.self) private var model
    @State private var line = ""
    @State private var scanning = false
    @State private var working = false
    @State private var failure: String?
    #if os(iOS)
    private static let command = "local-helper secretary pair"
    #else
    private static let command = "~/Desktop/local-helper/.venv/bin/local-helper secretary pair --copy"
    #endif

    var body: some View {
        ScrollView {
            VStack(spacing: 18) {
                Image(systemName: "lock.laptopcomputer")
                    .font(.system(size: 54))
                    .foregroundStyle(.tint)
                    .padding(.top, 48)
                Text("和家里的 Mac 配对").font(.title2.bold())
                #if os(iOS)
                Text("在 Mac 的终端里运行下面这条命令，再用这台 iPhone 扫它显示的二维码。")
                #else
                Text("在终端里运行下面这条命令，配对的那一行就在剪贴板里了，粘贴到这里。")
                #endif
                VStack(spacing: 8) {
                    Text(verbatim: Self.command)
                        .font(.callout.monospaced())
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(.fill.tertiary, in: RoundedRectangle(cornerRadius: 8))
                        .textSelection(.enabled)
                    #if os(macOS)
                    Button("复制命令") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(Self.command, forType: .string)
                    }
                    #endif
                }
                #if os(iOS)
                Button { scanning = true } label: {
                    Label("扫描二维码", systemImage: "qrcode.viewfinder").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(working)
                #else
                TextField("{\"lh_pair\":1, …}", text: $line, axis: .vertical)
                    .lineLimit(3...6)
                    .textFieldStyle(.roundedBorder)
                    .font(.callout.monospaced())
                Button("配对") { pair(line) }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .keyboardShortcut(.defaultAction)
                    .disabled(line.isEmpty || working)
                #endif
                if working {
                    ProgressView("正在配对…")
                }
                if let failure {
                    Label(failure, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.red)
                }
                Text("配好以后，App 只认这台 Mac 的公钥。配对码 15 分钟内有效，只能用一次。")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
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
                pair(code)
            }
        }
        #endif
    }

    private func pair(_ text: String) {
        working = true
        failure = nil
        Task {
            do {
                try await model.pair(line: text)
                try await SystemHooks.afterPairing(model)
            } catch {
                failure = SecretaryError.message(error)
            }
            working = false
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
