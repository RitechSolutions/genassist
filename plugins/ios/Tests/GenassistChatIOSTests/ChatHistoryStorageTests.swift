import Foundation
import Testing
#if canImport(UIKit)
import UIKit
#endif
@testable import GenassistChatIOS

/// In-memory stand-in for the protected history file.
final class InMemoryProtectedStore: ProtectedDataStore, @unchecked Sendable {
    private let lock = NSLock()
    private var values: [String: Data] = [:]
    /// When true, every write fails.
    var failWrites = false
    /// When true, a saved value can't be read, written or deleted, like a file with complete
    /// protection while the device is locked (or not yet unlocked since a restart).
    var locked = false

    func read(forKey key: String) -> ProtectedRead {
        lock.withLock {
            guard let data = values[key] else { return .absent }
            return locked ? .unavailable : .data(data)
        }
    }

    @discardableResult func write(_ data: Data, forKey key: String) -> Bool {
        lock.withLock {
            guard !failWrites, !locked else { return false }
            values[key] = data
            return true
        }
    }

    @discardableResult func remove(forKey key: String) -> Bool {
        lock.withLock {
            guard !locked else { return false }
            values[key] = nil
            return true
        }
    }

    /// What is saved, read past the lock.
    func savedMessages(forKey key: String) throws -> [Message]? {
        try lock.withLock { try values[key].map { try JSONDecoder().decode([Message].self, from: $0) } }
    }
}

private func message(_ text: String, speaker: String = "customer", at seconds: Int) -> Message {
    let time = ISO8601DateFormatter().string(from: Date(timeIntervalSince1970: 1_761_861_600 + Double(seconds)))
    return Message(createTime: time, startTime: 0, endTime: 0.01, speaker: speaker, text: text)
}

/// Stands in for the chat screen (GenassistChat): its list grows through the message handler
/// and is replaced through the history reload handler.
@MainActor final class ChatScreen {
    var texts: [String] = []
    var received: [String] = []
    var reloads = 0
}

/// ChatService keeps the chat history in the protected store, not in UserDefaults.
/// `.serialized`: the stub server's newer messages are shared between tests.
@MainActor
@Suite(.serialized) struct ChatHistoryStorageTests {
    let tenant = "history-tests-\(UUID().uuidString)"
    let keychain = InMemorySecureStore()
    let history = InMemoryProtectedStore()
    let defaults = UserDefaults.standard

    var messagesKey: String { "genassist_conversation_messages_tenant_\(tenant)" }
    var conversationKey: String { "genassist_conversation_id_tenant_\(tenant)" }
    var readyKey: String { "genassist_secure_store_ready_tenant_\(tenant)" }

    let earlier = [message("Where is my order?", at: 0), message("It ships today.", speaker: "agent", at: 5)]

    func makeService() -> ChatService {
        _ = URLProtocol.registerClass(StubChatAPI.self)
        return ChatService(
            baseURL: "https://\(StubChatAPI.host)",
            apiKey: "test-key",
            metadata: ChatMetadata(userInfo: [:]),
            useWs: false,
            tenant: tenant,
            secureStore: keychain,
            historyStore: history
        )
    }

    /// A service the way the chat view uses it: messages go through its handler.
    func openChat() -> ChatService {
        let service = makeService()
        service.setMessageHandler { _ in }
        return service
    }

    /// A service with a chat screen open on it, the way GenassistChat sets one up.
    func openChat(on screen: ChatScreen) -> ChatService {
        let service = makeService()
        service.setMessageHandler { message in
            screen.texts.append(message.text)
            screen.received.append(message.text)
        }
        service.setHistoryReloadHandler { history in
            screen.texts = history.map(\.text)
            screen.reloads += 1
        }
        screen.texts = service.getMessages().map(\.text)
        return service
    }

    /// A started conversation whose saved history is `earlier`.
    func saveConversationWithEarlierHistory() async throws {
        _ = try await openChat().startConversation()
        history.write(try JSONEncoder().encode(earlier), forKey: messagesKey)
    }

    func saveLegacyHistory(_ messages: [Message]) throws {
        defaults.set(try JSONEncoder().encode(messages), forKey: messagesKey)
    }

    func cleanUp() {
        StubChatAPI.newerMessages = []
        for key in [messagesKey, conversationKey, readyKey] {
            defaults.removeObject(forKey: key)
        }
    }

    func texts(_ messages: [Message]?) -> [String] { (messages ?? []).map(\.text) }

    /// Waits for `condition`, for up to two seconds.
    func eventually(_ condition: () -> Bool) async throws -> Bool {
        for _ in 0..<40 {
            if condition() { return true }
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        return condition()
    }

    // MARK: Saving

    @Test func savesTheHistoryInTheProtectedStoreNotUserDefaults() async throws {
        defer { cleanUp() }
        let service = openChat()
        _ = try await service.startConversation()

        try await service.sendMessage("My card ends in 4242")

        #expect(texts(try history.savedMessages(forKey: messagesKey)) == ["My card ends in 4242"])
        #expect(defaults.object(forKey: messagesKey) == nil)
    }

    @Test func aRelaunchShowsTheSavedHistory() async throws {
        defer { cleanUp() }
        let service = openChat()
        _ = try await service.startConversation()
        try await service.sendMessage("Hello")

        #expect(texts(makeService().getMessages()) == ["Hello"])
    }

    // MARK: Moving an older SDK version's history

    @Test func movesTheHistoryAnOlderSdkKeptInUserDefaults() throws {
        defer { cleanUp() }
        try saveLegacyHistory(earlier)

        let service = makeService()

        #expect(texts(service.getMessages()) == texts(earlier))
        #expect(texts(try history.savedMessages(forKey: messagesKey)) == texts(earlier))
        #expect(defaults.object(forKey: messagesKey) == nil)
        #expect(texts(makeService().getMessages()) == texts(earlier))
    }

    @Test func keepsTheOldHistoryWhenItCantBeMovedYet() throws {
        defer { cleanUp() }
        try saveLegacyHistory(earlier)
        history.failWrites = true

        let service = makeService()

        // The chat still shows it, and the old copy stays until the move works.
        #expect(texts(service.getMessages()) == texts(earlier))
        #expect(defaults.object(forKey: messagesKey) != nil)

        history.failWrites = false
        let relaunched = makeService()

        #expect(texts(relaunched.getMessages()) == texts(earlier))
        #expect(texts(try history.savedMessages(forKey: messagesKey)) == texts(earlier))
        #expect(defaults.object(forKey: messagesKey) == nil)
    }

    @Test func anOldHistoryThatShowsUpLaterIsKeptInFront() async throws {
        defer { cleanUp() }
        // UserDefaults can't be read at a launch before the first unlock: the old history
        // is only seen on a later save.
        let service = openChat()
        _ = try await service.startConversation()
        try saveLegacyHistory(earlier)

        try await service.sendMessage("One more thing")

        #expect(texts(try history.savedMessages(forKey: messagesKey)) == texts(earlier) + ["One more thing"])
        #expect(defaults.object(forKey: messagesKey) == nil)
    }

    // MARK: Reopening the chat

    @Test func aRelaunchFetchesTheMessagesNewerThanTheSavedOnes() async throws {
        defer { cleanUp() }
        let service = openChat()
        _ = try await service.startConversation()
        try saveLegacyHistory(earlier)
        _ = makeService() // moves them into the protected store
        StubChatAPI.newerMessages = [message("Your order has shipped.", speaker: "agent", at: 60)]

        let relaunched = makeService()

        #expect(texts(relaunched.getMessages()).prefix(2) == texts(earlier)[...])
        #expect(try await eventually { relaunched.getMessages().count == 3 })
        #expect(relaunched.getMessages().last?.text == "Your order has shipped.")
        let lastRead = try #require(StubChatAPI.conversationReads.last)
        #expect(lastRead.query?.contains("from_create_datetime_messages=") == true)
        #expect(try await eventually { (try? history.savedMessages(forKey: messagesKey))?.count == 3 })
    }

    @Test func aRelaunchWithTheChatOpenAddsEachNewerMessageOnce() async throws {
        defer { cleanUp() }
        try await saveConversationWithEarlierHistory()
        StubChatAPI.newerMessages = [message("Your order has shipped.", speaker: "agent", at: 60)]
        let screen = ChatScreen()

        let relaunched = openChat(on: screen)

        #expect(try await eventually { relaunched.getMessages().count > 2 })
        let expected = texts(earlier) + ["Your order has shipped."]
        #expect(texts(relaunched.getMessages()) == expected)
        #expect(screen.texts == expected)
        #expect(try await eventually { texts(try? history.savedMessages(forKey: messagesKey)) == expected })
    }

    // MARK: New conversation

    @Test func resetRemovesTheSavedHistory() async throws {
        defer { cleanUp() }
        try saveLegacyHistory(earlier)
        let service = openChat()
        #expect(try history.savedMessages(forKey: messagesKey) != nil)

        service.resetConversation()

        #expect(service.getMessages().isEmpty)
        #expect(try history.savedMessages(forKey: messagesKey) == nil)
        #expect(defaults.object(forKey: messagesKey) == nil)
        #expect(makeService().getMessages().isEmpty)
    }

    // MARK: Locked device

    @Test func aLaunchBeforeTheFirstUnlockLosesNoHistory() async throws {
        defer { cleanUp() }
        let first = openChat()
        _ = try await first.startConversation()
        try await first.sendMessage("Saved before the restart")
        history.locked = true // relaunched in the background, before the first unlock

        let service = openChat()

        // The chat still works...
        #expect(service.getMessages().isEmpty)
        try await service.sendMessage("Sent while locked")
        // ...and the saved history is not replaced by the shorter one.
        history.locked = false
        #expect(texts(try history.savedMessages(forKey: messagesKey)) == ["Saved before the restart"])

        // Once unlocked, the saved history is read and the newer message kept after it.
        #expect(texts(service.getMessages()) == ["Saved before the restart", "Sent while locked"])
        try await service.sendMessage("After unlocking")
        #expect(texts(try history.savedMessages(forKey: messagesKey))
                == ["Saved before the restart", "Sent while locked", "After unlocking"])
    }

    @Test func unlockingWithTheChatOpenAddsEachNewerMessageOnce() async throws {
        defer { cleanUp() }
        try await saveConversationWithEarlierHistory()
        StubChatAPI.newerMessages = [message("Your order has shipped.", speaker: "agent", at: 60)]
        history.locked = true
        let screen = ChatScreen()
        let service = openChat(on: screen)
        #expect(screen.texts.isEmpty)

        history.locked = false
        _ = service.getMessages()

        #expect(try await eventually { service.getMessages().count > 2 })
        let expected = texts(earlier) + ["Your order has shipped."]
        #expect(texts(service.getMessages()) == expected)
        #expect(try await eventually { texts(try? history.savedMessages(forKey: messagesKey)) == expected })
        #expect(try await eventually { screen.texts == expected })
    }

    @Test func unlockingFetchesAReplySentWhileTheAppWasClosed() async throws {
        defer { cleanUp() }
        try await saveConversationWithEarlierHistory()
        history.locked = true
        let screen = ChatScreen()
        let service = openChat(on: screen)
        try await service.sendMessage("Sent while locked")
        // The server has the reply sent while the app was closed, and its own copy of the
        // message sent now, with the time written in its own format.
        let sent = try #require(service.getMessages().last)
        let sentAt = try #require(ISO8601DateFormatter().date(from: sent.createTime))
        let serverFormat = DateFormatter()
        serverFormat.locale = Locale(identifier: "en_US_POSIX")
        serverFormat.timeZone = TimeZone(identifier: "UTC")
        serverFormat.dateFormat = "yyyy-MM-dd HH:mm:ss.SSSSSSxxx"
        StubChatAPI.newerMessages = [
            message("Answered while closed", speaker: "agent", at: 60),
            Message(createTime: serverFormat.string(from: sentAt), startTime: 0, endTime: 0.01,
                    speaker: "customer", text: "Sent while locked"),
        ]

        history.locked = false
        _ = service.getMessages()

        let expected = texts(earlier) + ["Answered while closed", "Sent while locked"]
        #expect(try await eventually { texts(service.getMessages()) == expected })
        #expect(texts(service.getMessages()) == expected)
        #expect(try await eventually { texts(try? history.savedMessages(forKey: messagesKey)) == expected })
        #expect(try await eventually { screen.texts == expected })
        // Asked from the last saved message (5 s), not from the message sent while locked.
        let lastRead = try #require(StubChatAPI.conversationReads.last)
        #expect(lastRead.query?.contains("22:00:06") == true)
    }

    @Test func historyReadAfterUnlockingReachesTheOpenChatScreen() async throws {
        defer { cleanUp() }
        try await saveConversationWithEarlierHistory()
        history.locked = true
        let screen = ChatScreen()
        let service = openChat(on: screen)
        try await service.sendMessage("Sent while locked")
        #expect(screen.texts == ["Sent while locked"])

        history.locked = false
        try await service.sendMessage("After unlocking")

        let expected = texts(earlier) + ["Sent while locked", "After unlocking"]
        #expect(texts(service.getMessages()) == expected)
        #expect(try await eventually { screen.texts == expected })
        #expect(screen.received == ["Sent while locked", "After unlocking"])
    }

    #if canImport(UIKit)
    @Test func writesTheHistoryOnceTheDeviceIsUnlocked() async throws {
        defer { cleanUp() }
        let first = openChat()
        _ = try await first.startConversation()
        try await first.sendMessage("Saved before the restart")
        history.locked = true

        let service = openChat()
        try await service.sendMessage("Sent while locked")

        history.locked = false
        NotificationCenter.default.post(name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)

        #expect(try await eventually {
            texts(try? history.savedMessages(forKey: messagesKey)) == ["Saved before the restart", "Sent while locked"]
        })
    }
    #endif

    @Test func aSaveRefusedWhileUnlockedIsWrittenOnTheNextSave() async throws {
        defer { cleanUp() }
        let service = openChat()
        _ = try await service.startConversation()
        history.failWrites = true
        try await service.sendMessage("First")
        #expect(try history.savedMessages(forKey: messagesKey) == nil)

        history.failWrites = false
        try await service.sendMessage("Second")

        #expect(texts(try history.savedMessages(forKey: messagesKey)) == ["First", "Second"])
    }
}

/// The file store itself, on disk in a temporary folder.
@Suite struct ProtectedFileStoreTests {
    let directory = FileManager.default.temporaryDirectory
        .appendingPathComponent("genassist-history-\(UUID().uuidString)", isDirectory: true)
    var store: ProtectedFileStore { ProtectedFileStore(directory: directory) }
    let key = "genassist_conversation_messages_tenant_acme_customer_jane@example.com"

    @Test func writesReadsAndRemovesAValue() {
        defer { try? FileManager.default.removeItem(at: directory) }
        #expect(store.read(forKey: key) == .absent)

        #expect(store.write(Data("[1]".utf8), forKey: key))
        #expect(store.read(forKey: key) == .data(Data("[1]".utf8)))
        #expect(store.write(Data("[1,2]".utf8), forKey: key))
        #expect(store.read(forKey: key) == .data(Data("[1,2]".utf8)))

        #expect(store.remove(forKey: key))
        #expect(store.read(forKey: key) == .absent)
        #expect(store.remove(forKey: key), "removing nothing is not a failure")
    }

    @Test func theFileIsProtectedAndKeptOutOfBackups() throws {
        defer { try? FileManager.default.removeItem(at: directory) }
        store.write(Data("[]".utf8), forKey: key)
        let file = store.fileURL(forKey: key)

        let folderValues = try directory.resourceValues(forKeys: [.isExcludedFromBackupKey])
        #expect(folderValues.isExcludedFromBackup == true)
        // The simulator runs on the Mac's file system, which has no iOS data protection
        // classes, so the class can only be checked on a device.
        #if os(iOS) && !targetEnvironment(simulator)
        let protection = try FileManager.default.attributesOfItem(atPath: file.path)[.protectionKey] as? FileProtectionType
        #expect(protection == .complete)
        #endif
    }

    @Test func onlyItsOwnFolderGetsCompleteProtection() throws {
        // The app's Application Support folder doesn't exist yet on a fresh install.
        let root = directory
        let appSupport = root.appendingPathComponent("Application Support", isDirectory: true)
        let store = ProtectedFileStore(directory: appSupport.appendingPathComponent("GenassistChatIOS", isDirectory: true))
        defer { try? FileManager.default.removeItem(at: root) }

        #expect(store.write(Data("[]".utf8), forKey: key))
        #expect(store.read(forKey: key) == .data(Data("[]".utf8)))
        #if os(iOS) && !targetEnvironment(simulator)
        let protection = try FileManager.default.attributesOfItem(atPath: appSupport.path)[.protectionKey] as? FileProtectionType
        #expect(protection != .complete)
        #endif
    }

    @Test func theFileNameDoesNotShowTheKey() {
        let name = store.fileURL(forKey: key).lastPathComponent
        #expect(!name.contains("acme"))
        #expect(!name.contains("jane"))
        #expect(name != store.fileURL(forKey: key + "x").lastPathComponent)
    }
}
