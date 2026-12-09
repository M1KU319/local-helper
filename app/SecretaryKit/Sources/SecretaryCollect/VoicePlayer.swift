import Foundation
import Observation

/// 放录音的底层：真的在 iPhone 上用 AVAudioPlayer（`AudioPlayerEngine`），演示和测试用 `FakePlayerEngine`。
@MainActor
public protocol PlayerEngine: AnyObject {
    /// 开会话，开始放；放完调 `onFinish`。
    func play(_ url: URL, onFinish: @escaping @MainActor () -> Void) throws
    /// 停下（不关会话）。
    func stop()
    /// 关会话：别的 App 被打断的声音能接着放。
    func releaseSession()
}

/// 放还没传走的录音。放完、或者放着被打断（来电之类），都回到没在放。
///
/// 放和录共用一个音频会话：放完关会话，会把正在录的录音器一起停掉。所以：
/// - 只在录音器闲着时能放；开始录之前先停掉正在放的（`VoiceRecorder.start`）。
/// - 停下时（放完、点停、删掉正在放的这一条），录音器不闲着就不关会话。
@MainActor
@Observable
public final class VoicePlayer {
    public private(set) var playing: String?
    @ObservationIgnored let engine: any PlayerEngine
    @ObservationIgnored weak var recorder: VoiceRecorder?

    public init(engine: any PlayerEngine) {
        self.engine = engine
    }

    /// 放这一条。录音器不闲着时不放，返回 false。
    @discardableResult
    public func play(_ id: String, url: URL) throws -> Bool {
        guard recorder?.phase ?? .idle == .idle else { return false }
        stop()
        try engine.play(url) { [weak self] in
            if self?.playing == id { self?.stop() }
        }
        playing = id
        return true
    }

    public func stop() {
        guard playing != nil else { return }
        engine.stop()
        playing = nil
        if recorder?.phase ?? .idle == .idle { engine.releaseSession() }
    }
}

/// 假的播放器：演示、测试用（不出声）。`finish()` 当作放完了；`interrupt()` 当作放着被打断（真的播放器也是按放完了说）。
@MainActor
public final class FakePlayerEngine: PlayerEngine {
    var onFinish: (@MainActor () -> Void)?
    public private(set) var playingURL: URL?
    public private(set) var releases = 0

    public init() {}

    public func play(_ url: URL, onFinish: @escaping @MainActor () -> Void) throws {
        playingURL = url
        self.onFinish = onFinish
    }

    public func stop() {
        playingURL = nil
    }

    public func releaseSession() {
        releases += 1
    }

    public func finish() {
        onFinish?()
    }

    public func interrupt() {
        onFinish?()
    }
}
