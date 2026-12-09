import SecretaryLive
import UserNotifications

/// 通知扩展（接口 4.5）：从共享钥匙串组读推送私钥和 Mac 的推送发件公钥，解开推送，换上真的标题和摘要。
/// 解不开，或者快到时间了，就显示 Apple 看得到的占位字“有新消息”。
final class NotificationService: UNNotificationServiceExtension {
    private var placeholder: UNNotificationContent?
    private var deliver: ((UNNotificationContent) -> Void)?

    override func didReceive(_ request: UNNotificationRequest,
                             withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        placeholder = request.content
        deliver = contentHandler
        do {
            guard let lh = request.content.userInfo["lh"] as? [AnyHashable: Any],
                  let secrets = try KeychainCredentialStore.forThisApp().pushSecrets()
            else { return contentHandler(request.content) }
            let message = try PushBox.open(lh, pushKey: secrets.key, macKeys: secrets.macKeys)
            let content = request.content.mutableCopy() as! UNMutableNotificationContent
            content.title = message.title
            content.body = message.body
            content.threadIdentifier = message.conversationID
            content.userInfo = ["conversation_id": message.conversationID, "message_id": message.messageID]
            contentHandler(content)
        } catch {
            contentHandler(request.content)
        }
    }

    override func serviceExtensionTimeWillExpire() {
        if let deliver, let placeholder { deliver(placeholder) }
    }
}
