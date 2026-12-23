#if os(macOS)
import CoreImage.CIFilterBuiltins
import SwiftUI
import SecretaryCore

/// Mac 版设置里的“添加 iPhone”：跟后台现要一份配对的内容，画成二维码给 iPhone 扫。过期了、用过了重新生成一份。
struct AddPhoneView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    /// 第几份：加一就重新要。
    @State private var round = 0
    @State private var shown: (line: String, invite: PairInvite)?
    @State private var expired = false
    @State private var failure: (any Error)?

    var body: some View {
        NavigationStack {
            VStack(spacing: 14) {
                if let failure {
                    PairFailure(error: failure)
                    again
                } else if let shown, shown.invite.url.isEmpty {
                    ContentUnavailableView("手机还连不上", systemImage: "network.slash",
                                           description: Text("手机要等隧道接好才连得上，接好以后再来这里添加。"))
                } else if expired {
                    ContentUnavailableView("二维码过期了", systemImage: "clock.badge.xmark")
                    again
                } else if let shown {
                    QRCode(text: shown.line)
                    Text("在 iPhone 上打开“秘书”，点“扫描二维码”，对着它扫。")
                    Text("15 分钟内有效（到 \(Fmt.short(shown.invite.expMs))），只能用一次。")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    again
                } else {
                    ProgressView("正在生成…")
                }
            }
            .multilineTextAlignment(.center)
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .navigationTitle("添加 iPhone")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } }
            }
        }
        .frame(width: 440, height: 500)
        .task(id: round) { await fetch() }
    }

    private var again: some View {
        Button("重新生成") { round += 1 }
    }

    private func fetch() async {
        (shown, expired, failure) = (nil, false, nil)
        do {
            let line = try await model.client.localInvite()
            let invite = try PairInvite(line: line, nowMs: Clock.nowMs)
            shown = (line, invite)
            try await Task.sleep(for: .milliseconds(invite.expMs - Clock.nowMs))
            expired = true
        } catch is CancellationError {
            // 关掉了，或者点了“重新生成”。
        } catch {
            failure = error
        }
    }
}

/// 二维码。深色时也是白底黑格，不然扫不出来。
struct QRCode: View {
    let text: String

    var body: some View {
        let image = Self.image(text)
        // 一格画成整数个点，边缘才齐。四周留四格白（图自带一格）。
        let cell = max(1, 300 / image.width)
        Image(decorative: image, scale: 1)
            .interpolation(.none)
            .resizable()
            .frame(width: CGFloat(image.width * cell), height: CGFloat(image.height * cell))
            .padding(CGFloat(3 * cell))
            .background(.white, in: RoundedRectangle(cornerRadius: 10))
            .accessibilityElement()
            .accessibilityLabel("给 iPhone 扫的配对二维码")
    }

    /// 一格一个像素。
    static func image(_ text: String) -> CGImage {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(text.utf8)
        filter.correctionLevel = "L"
        let out = filter.outputImage!
        return CIContext().createCGImage(out, from: out.extent)!
    }
}
#endif
