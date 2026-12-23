import CoreImage
import Testing
@testable import SecretaryCore
@testable import SecretaryUI

/// 给 iPhone 扫的二维码：系统自带的识别读出来的就是配对的那一行，一字不差。
@MainActor
struct QRCodeTests {
    @Test func readsBackAsTheSameLine() throws {
        let line = FakeSecretaryClient.sampleInvite(nowMs: 1_796_817_600_000)
        let big = CIImage(cgImage: QRCode.image(line)).samplingNearest().transformed(by: .init(scaleX: 4, y: 4))
        let detector = try #require(CIDetector(ofType: CIDetectorTypeQRCode, context: nil))
        let found = detector.features(in: big).compactMap { ($0 as? CIQRCodeFeature)?.messageString }
        #expect(found == [line])
    }
}
