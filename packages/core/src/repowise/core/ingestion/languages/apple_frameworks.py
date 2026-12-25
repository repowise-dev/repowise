"""Module names Apple's SDKs and the Swift toolchain provide.

``import CoreData`` names the SDK's module, whatever folder or file of a
repository has the same name. Swift itself does not say which modules those
are, so they are listed: the public frameworks of the iOS, macOS, tvOS, watchOS
and visionOS SDKs, and the toolchain's own modules.
"""

from __future__ import annotations

# fmt: off
APPLE_MODULES: frozenset[str] = frozenset({
    "Accelerate", "Accessibility", "Accounts", "ActivityKit", "AdAttributionKit",
    "AddressBook", "AddressBookUI", "AdServices", "AdSupport", "AppClip", "AppIntents",
    "AppKit", "AppleScriptKit", "AppTrackingTransparency", "ARKit", "AssetsLibrary",
    "AudioToolbox", "AudioUnit", "AuthenticationServices",
    "AutomaticAssessmentConfiguration", "AVFAudio", "AVFoundation", "AVKit", "AVRouting",
    "BackgroundAssets", "BackgroundTasks", "BrowserEngineKit", "BusinessChat", "CallKit",
    "CarPlay", "CFNetwork", "Charts", "Cinematic", "ClassKit", "ClockKit", "CloudKit",
    "Cocoa", "Combine", "CompositorServices", "Contacts", "ContactsUI", "CoreAudio",
    "CoreAudioKit", "CoreAudioTypes", "CoreBluetooth", "CoreData", "CoreFoundation",
    "CoreGraphics", "CoreHaptics", "CoreHID", "CoreImage", "CoreLocation", "CoreLocationUI",
    "CoreMedia", "CoreMediaIO", "CoreMIDI", "CoreML", "CoreMotion", "CoreNFC",
    "CoreServices", "CoreSpotlight", "CoreTelephony", "CoreText", "CoreTransferable",
    "CoreVideo", "CoreWLAN", "CreateML", "CryptoKit", "CryptoTokenKit", "Darwin",
    "DataDetection", "DeveloperToolsSupport", "DeviceActivity", "DeviceCheck",
    "DeviceDiscoveryUI", "DiskArbitration", "Dispatch", "DriverKit", "EndpointSecurity",
    "EventKit", "EventKitUI", "ExecutionPolicy", "ExposureNotification",
    "ExtensionFoundation", "ExtensionKit", "ExternalAccessory", "FamilyControls",
    "FileProvider", "FileProviderUI", "FinderSync", "ForceFeedback", "Foundation",
    "FoundationModels", "GameController", "GameKit", "GameplayKit", "GLKit",
    "GroupActivities", "GSS", "HealthKit", "HealthKitUI", "HomeKit", "Hypervisor", "iAd",
    "IdentityLookup", "IdentityLookupUI", "ImageIO", "ImagePlayground", "InputMethodKit",
    "Intents", "IntentsUI", "IOBluetooth", "IOBluetoothUI", "IOKit", "IOSurface",
    "JavaScriptCore", "LinkPresentation", "LocalAuthentication", "LockedCameraCapture",
    "ManagedSettings", "ManagedSettingsUI", "MapKit", "Matter", "MatterSupport",
    "MediaAccessibility", "MediaLibrary", "MediaPlayer", "MediaToolbox", "Messages",
    "MessageUI", "Metal", "MetalFX", "MetalKit", "MetalPerformanceShaders",
    "MetalPerformanceShadersGraph", "MetricKit", "MobileCoreServices", "ModelIO",
    "MultipeerConnectivity", "MusicKit", "NaturalLanguage", "NearbyInteraction", "Network",
    "NetworkExtension", "NewsstandKit", "NotificationCenter", "ObjectiveC", "Observation",
    "OpenAL", "OpenCL", "OpenDirectory", "OpenGL", "OpenGLES", "os", "OSLog", "PassKit",
    "PDFKit", "PencilKit", "PHASE", "Photos", "PhotosUI", "PlaygroundSupport",
    "PreferencePanes", "ProximityReader", "PushKit", "PushToTalk", "QuartzCore",
    "QuickLook", "QuickLookThumbnailing", "QuickLookUI", "RealityFoundation", "RealityKit",
    "RegexBuilder", "ReplayKit", "RoomPlan", "SafariServices", "SafetyKit", "SceneKit",
    "ScreenCaptureKit", "ScreenSaver", "ScreenTime", "ScriptingBridge", "Security",
    "SecurityFoundation", "SecurityInterface", "SensitiveContentAnalysis", "SensorKit",
    "ServiceManagement", "SharedWithYou", "SharedWithYouCore", "ShazamKit", "simd",
    "Social", "SoundAnalysis", "Speech", "SpriteKit", "StoreKit", "StoreKitTest", "Swift",
    "SwiftData", "SwiftUI", "Symbols", "Synchronization", "SystemConfiguration",
    "SystemExtensions", "TabularData", "Testing", "ThreadNetwork", "TipKit", "Translation",
    "TranslationUIProvider", "TVMLKit", "TVServices", "TVUIKit", "UIKit",
    "UniformTypeIdentifiers", "UserNotifications", "UserNotificationsUI",
    "VideoSubscriberAccount", "VideoToolbox", "Virtualization", "Vision", "VisionKit",
    "vmnet", "WatchConnectivity", "WatchKit", "WeatherKit", "WebKit", "WidgetKit",
    "WorkoutKit", "XCTest", "XPC",
})
