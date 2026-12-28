"""The types of Swift's library that the language itself uses."""

from __future__ import annotations

from ...frontend import LIBRARY
from ...types import Type


def library_key(name: str, arity: int = 0) -> str:
    return f"{LIBRARY}|{name}" + (f"`{arity}" if arity else "")


def _plain(name: str) -> Type:
    return ("c", library_key(name), ())


ANY = _plain("Any")
ANY_OBJECT = _plain("AnyObject")
ANY_HASHABLE = _plain("AnyHashable")
BOOL = _plain("Bool")
INT = _plain("Int")
DOUBLE = _plain("Double")
CGFLOAT = _plain("CGFloat")
STRING = _plain("String")
ERROR: Type = ("c", library_key("Error", 1), (None,))
VOID: Type = ("t", (), ())

OPTIONAL = library_key("Optional", 1)
_UNSURE = ("?",)
ARRAY = library_key("Array", 1)
SET = library_key("Set", 1)
DICTIONARY = library_key("Dictionary", 2)
RANGE = library_key("Range", 1)
CLOSED_RANGE = library_key("ClosedRange", 1)
FROM = library_key("PartialRangeFrom", 1)
UP_TO = library_key("PartialRangeUpTo", 1)
THROUGH = library_key("PartialRangeThrough", 1)

RAW_POINTER = _plain("UnsafeRawPointer")
#: The pointers that go as one that writes less, by their names.
POINTERS = {
    library_key("UnsafeMutablePointer", 1): library_key("UnsafePointer", 1),
    library_key("UnsafeMutableRawPointer"): library_key("UnsafeRawPointer"),
    library_key("UnsafeMutableBufferPointer", 1): library_key("UnsafeBufferPointer", 1),
    library_key("UnsafeMutableRawBufferPointer"): library_key("UnsafeRawBufferPointer"),
}

#: The types whose values go where those of a wider element are wanted.
COVARIANT = frozenset({ARRAY, SET, DICTIONARY, OPTIONAL})

WHOLE = frozenset(
    _plain(f"{sign}Int{size}") for sign in ("", "U") for size in ("", "8", "16", "32", "64")
)
REAL = frozenset({DOUBLE, _plain("Float"), CGFLOAT})
_TEXT = frozenset(map(_plain, ("Character", "Substring", "StaticString", "Unicode.Scalar")))

#: What a literal of each kind goes as besides its own type, and the protocols of the
#: other types that take one.
LITERALS: dict[str, tuple[frozenset[Type], tuple[str, ...]]] = {
    "Int": (WHOLE | REAL, ("ExpressibleByIntegerLiteral", "ExpressibleByFloatLiteral")),
    "Double": (REAL, ("ExpressibleByFloatLiteral",)),
    "String": (
        _TEXT,
        (
            "ExpressibleByStringLiteral",
            "ExpressibleByStringInterpolation",
            "ExpressibleByUnicodeScalarLiteral",
            "ExpressibleByExtendedGraphemeClusterLiteral",
        ),
    ),
    "Array": (frozenset(), ("ExpressibleByArrayLiteral",)),
    "Dictionary": (frozenset(), ("ExpressibleByDictionaryLiteral",)),
}


def _words(names: str) -> frozenset[str]:
    return frozenset(names.split())


#: The protocols of the library that the stubs write on each type that has them.
STATED = _words(
    "AdditiveArithmetic Numeric SignedNumeric BinaryInteger FixedWidthInteger SignedInteger"
    " UnsignedInteger FloatingPoint BinaryFloatingPoint StringProtocol"
)


def _above(**listed: str) -> dict[str, str]:
    return {name: above for above, names in listed.items() for name in names.split()}


#: What the classes of Apple's frameworks derive from that others extend most.
ABOVE = _above(
    NSObject="UIResponder NSResponder NSAttributedString CALayer UIColor NSColor UIImage NSImage"
    " UIFont UIBezierPath UIGestureRecognizer UIPresentationController NSManagedObject Operation",
    UIResponder="UIView UIViewController UIApplication UIWindowScene",
    UIView="UIControl UILabel UIImageView UIScrollView UIStackView UIWindow UITableViewCell"
    " UITableViewHeaderFooterView UICollectionReusableView UIToolbar UINavigationBar UITabBar"
    " UISearchBar UIProgressView UIActivityIndicatorView UIVisualEffectView UIPickerView"
    " WKWebView MKMapView MKAnnotationView MTKView UIInputView",
    UIControl="UIButton UITextField UISwitch UISlider UISegmentedControl UIStepper UIPageControl"
    " UIDatePicker UIRefreshControl",
    UIScrollView="UITableView UICollectionView UITextView",
    UICollectionReusableView="UICollectionViewCell",
    UICollectionViewCell="UICollectionViewListCell",
    UITextField="UISearchTextField",
    UIViewController="UINavigationController UITabBarController UISplitViewController"
    " UITableViewController UICollectionViewController UIPageViewController UIAlertController"
    " UISearchController UIActivityViewController UIHostingController UIInputViewController",
    NSResponder="NSView NSViewController NSWindow NSWindowController NSApplication",
    NSView="NSControl NSTextView NSScrollView NSStackView NSTableCellView NSVisualEffectView NSBox",
    NSControl="NSButton NSTextField NSImageView NSTableView NSSlider NSSegmentedControl",
    NSTableView="NSOutlineView",
    NSViewController="NSSplitViewController NSTabViewController NSHostingController",
    NSAttributedString="NSMutableAttributedString",
    NSMutableAttributedString="NSTextStorage",
    NSLayoutAnchor="NSLayoutDimension NSLayoutXAxisAnchor NSLayoutYAxisAnchor",
    CALayer="CAShapeLayer CAGradientLayer CATextLayer CAMetalLayer",
    View="AnyView AsyncImage Button Canvas Chart Color ColorPicker Content ControlGroup DatePicker"
    " DisclosureGroup Divider EditButton EllipticalGradient EmptyView EquatableView ForEach Form"
    " Gauge GeometryReader Grid GridRow Group GroupBox HSplitView HStack Image KeyframeAnimator"
    " Label LabeledContent LazyHGrid LazyHStack LazyVGrid LazyVStack LinearGradient Link List Map"
    " Menu MeshGradient ModifiedContent MultiDatePicker NavigationLink NavigationSplitView"
    " NavigationStack NavigationView OutlineGroup PasteButton PhaseAnimator PhotosPicker Picker"
    " ProgressView RadialGradient AngularGradient RenameButton ScrollView ScrollViewReader Section"
    " SecureField SettingsLink Shape ShareLink SignInWithAppleButton Slider Spacer SpriteView"
    " Stepper Table TabView Text TextEditor TextField TimelineView Toggle VSplitView VStack"
    " VideoPlayer ViewThatFits ZStack",
    Shape="AnyShape Capsule Circle ContainerRelativeShape Ellipse InsettableShape Path Rectangle"
    " RoundedRectangle UnevenRoundedRectangle",
    ToolbarContent="CustomizableToolbarContent ToolbarItem ToolbarItemGroup ToolbarSpacer"
    " ToolbarTitleMenu",
    Scene="DocumentGroup ImmersiveSpace MenuBarExtra Settings UtilityWindow Window WindowGroup",
    Commands="CommandGroup CommandMenu EmptyCommands InspectorCommands SidebarCommands"
    " TextEditingCommands TextFormattingCommands ToolbarCommands",
    Gesture="AnyGesture DragGesture ExclusiveGesture LongPressGesture MagnificationGesture"
    " MagnifyGesture RotateGesture RotationGesture SequenceGesture SimultaneousGesture"
    " SpatialTapGesture TapGesture",
)
#: What every view of SwiftUI is.
VIEW: Type = ("x", "View", ())
#: The protocols of SwiftUI whose methods give another one of theirs.
BUILDERS = frozenset(
    ("x", name, ()) for name in ("View", "ToolbarContent", "Scene", "Commands", "Gesture")
)
#: What a style of SwiftUI is given, and which of its parts are views.
OF_STYLE: Type = ("x", "Configuration", ())
PARTS_OF_STYLE = _words("label content icon title trigger")
#: The static members of outside types that give an instance of the type.
ONE_OF_ITSELF = _words(
    "default shared sharedInstance standard main current general systemFont boldSystemFont"
    " italicSystemFont monospacedSystemFont monospacedDigitSystemFont preferredFont"
)
#: The methods of outside types that give another one of the type.
LIKE_ITSELF = _words(
    "addingTimeInterval appendingPathComponent appendingPathExtension deletingLastPathComponent"
    " deletingPathExtension resizableImage resolvedColor withAlphaComponent withConfiguration"
    " withRenderingMode withSize withTintColor resizable renderingMode interpolation antialiased"
)


def _signatures(**written: str) -> dict[str, tuple[tuple[str, str], ...]]:
    """``f(a:b:)`` of each class by its name: the class and the labels."""
    found: dict[str, tuple[tuple[str, str], ...]] = {}
    for owner, listed in written.items():
        for one in listed.split():
            name, _, labels = one.rstrip(")").partition("(")
            found[name] = (*found.get(name, ()), (owner, labels))
    return found


#: Methods of Apple's frameworks that repos give a second form with a parameter that can be
#: left out: a call without it runs their own.
OF_APPLE = _signatures(
    UIView="addSubview(_:) insertSubview(_:at:) insertSubview(_:aboveSubview:)"
    " insertSubview(_:belowSubview:) addGestureRecognizer(_:) animate(withDuration:animations:)"
    " animate(withDuration:animations:completion:) layoutIfNeeded() setNeedsLayout() draw(_:)"
    " animate(withDuration:delay:options:animations:completion:)",
    NSView="addSubview(_:) addSubview(_:positioned:relativeTo:) addGestureRecognizer(_:) draw(_:)",
    UIStackView="addArrangedSubview(_:)",
    NSStackView="addArrangedSubview(_:)",
    UIViewController="addChild(_:) present(_:animated:) present(_:animated:completion:)"
    " dismiss(animated:) dismiss(animated:completion:) show(_:sender:)"
    " performSegue(withIdentifier:sender:)",
    NSViewController="addChild(_:) dismiss(_:) performSegue(withIdentifier:sender:)",
    UINavigationController="pushViewController(_:animated:) popViewController(animated:)"
    " popToRootViewController(animated:) popToViewController(_:animated:)"
    " setViewControllers(_:animated:)",
    UITabBarController="setViewControllers(_:animated:)",
    UIPageViewController="setViewControllers(_:direction:animated:)"
    " setViewControllers(_:direction:animated:completion:)",
    UIResponder="becomeFirstResponder() resignFirstResponder()",
    UIControl="addTarget(_:action:for:)",
    UIButton="setTitle(_:for:) setImage(_:for:) setBackgroundImage(_:for:)"
    " setAttributedTitle(_:for:)",
    UIScrollView="scrollRectToVisible(_:animated:) setContentOffset(_:animated:)",
    UITableView="reloadData() reloadSections(_:with:) reloadRows(at:with:)"
    " selectRow(at:animated:scrollPosition:) deselectRow(at:animated:)"
    " scrollToRow(at:at:animated:) dequeueReusableCell(withIdentifier:)"
    " dequeueReusableCell(withIdentifier:for:) register(_:forCellReuseIdentifier:)"
    " register(_:forHeaderFooterViewReuseIdentifier:)",
    NSTableView="reloadData()",
    UICollectionView="reloadData() reloadSections(_:) scrollToItem(at:at:animated:)"
    " dequeueReusableCell(withReuseIdentifier:for:) register(_:forCellWithReuseIdentifier:)",
    NSObject="perform(_:) perform(_:with:) perform(_:with:afterDelay:)"
    " addObserver(_:forKeyPath:options:context:) removeObserver(_:forKeyPath:)",
    NotificationCenter="addObserver(_:selector:name:object:) removeObserver(_:)"
    " addObserver(forName:object:queue:using:) removeObserver(_:name:object:) post(_:)"
    " post(name:object:) post(name:object:userInfo:)",
    URLSession="data(for:) data(from:) data(for:delegate:) data(from:delegate:) dataTask(with:)"
    " dataTask(with:completionHandler:)",
    UserDefaults="object(forKey:) set(_:forKey:)",
    NSManagedObjectContext="save() fetch(_:) perform(_:) object(with:)",
    UIImage="draw(at:) draw(in:)",
    NSImage="draw(in:)",
    NSAttributedString="draw(at:) draw(in:) draw(with:options:context:)",
    UIBezierPath="fill() stroke()",
    NSString="draw(at:withAttributes:) draw(in:withAttributes:)",
    View="padding() padding(_:) padding(_:_:) frame(width:) frame(height:) frame(width:height:)"
    " frame(width:height:alignment:) frame(maxWidth:) frame(maxHeight:) frame(maxWidth:maxHeight:)"
    " frame(minWidth:) frame(maxWidth:alignment:) background(_:) background(_:alignment:)"
    " background(alignment:content:) background(content:) background(_:in:) overlay(_:)"
    " overlay(_:alignment:) overlay(alignment:content:) overlay(content:) foregroundColor(_:)"
    " font(_:) onTapGesture(perform:) onTapGesture(count:perform:) onAppear() onAppear(perform:)"
    " sheet(isPresented:content:) sheet(isPresented:onDismiss:content:) sheet(item:content:)"
    " sheet(item:onDismiss:content:) alert(isPresented:content:) alert(item:content:)"
    " alert(_:isPresented:actions:) alert(_:isPresented:actions:message:)",
)


def _all_hold(holders: str, **listed: str) -> dict[str, dict[str, str]]:
    """The properties of each type that every one of *holders* has."""
    return {
        name: dict.fromkeys(holders.split(), of)
        for of, names in listed.items()
        for name in names.split()
    }


#: The parts of a type of Apple's that hold one of another.
PARTS: dict[str, dict[str, str]] = {
    "view": {"UIViewController": "UIView", "NSViewController": "NSView"},
    "superview": {"UIView": "UIView", "NSView": "NSView"},
    "window": {"UIView": "UIWindow", "NSView": "NSWindow", "NSWindowController": "NSWindow"},
    "contentView": {"NSWindow": "NSView", "UITableViewCell": "UIView", "UICollectionViewCell": "UIView"},
    "navigationController": {"UIViewController": "UINavigationController"},
    "tabBarController": {"UIViewController": "UITabBarController"},
    "navigationBar": {"UINavigationController": "UINavigationBar"},
    "layer": {"UIView": "CALayer", "NSView": "CALayer"},
    **_all_hold(
        "UIView NSView UILayoutGuide NSLayoutGuide",
        NSLayoutXAxisAnchor="leadingAnchor trailingAnchor leftAnchor rightAnchor centerXAnchor",
        NSLayoutYAxisAnchor="topAnchor bottomAnchor centerYAnchor",
        NSLayoutDimension="widthAnchor heightAnchor",
    ),
    **_all_hold("UIView NSView", NSLayoutYAxisAnchor="firstBaselineAnchor lastBaselineAnchor"),
    "safeAreaLayoutGuide": {"UIView": "UILayoutGuide", "NSView": "NSLayoutGuide"},
    **_all_hold(
        "UIView", UILayoutGuide="layoutMarginsGuide readableContentGuide keyboardLayoutGuide"
    ),
    **_all_hold("UIScrollView", UILayoutGuide="contentLayoutGuide frameLayoutGuide"),
    **_all_hold(
        "URL",
        String="absoluteString lastPathComponent path pathExtension relativePath relativeString",
    ),
}
#: The methods of a type of Apple's that give one of another.
GIVES: dict[str, dict[str, str]] = {
    "constraint": {"NSLayoutAnchor": "NSLayoutConstraint"},
    "path": {"URL": "String"},
}


def of_library(name: str) -> Type:
    """The type *name* of :data:`PARTS` and :data:`GIVES`."""
    return STRING if name == "String" else ("x", name, ())


def classes_above(name: str) -> tuple[str, ...]:
    """The class *name* of Apple's and those it derives from."""
    found = [name]
    while (above := ABOVE.get(found[-1])) is not None:
        found.append(above)
    return tuple(found)


def optional(t: Type) -> Type:
    """A *t* that may be missing."""
    t = sure(t)
    return t if is_optional(t) else ("c", OPTIONAL, (t,))


def unsure(t: Type) -> Type:
    """A *t* or an optional of it, where nobody can tell which: ``Double(x)`` of an unread
    ``x`` is optional for a text and not for a number."""
    return ("l", t, _UNSURE)


def is_unsure(t: Type) -> bool:
    return t is not None and t[0] == "l" and t[2] == _UNSURE


def sure(t: Type) -> Type:
    """*t*, or the type itself where it may be an optional of it."""
    return t[1] if t is not None and is_unsure(t) else t


def is_optional(t: Type) -> bool:
    return t is not None and t[0] == "c" and t[1] == OPTIONAL


def stripped(t: Type) -> Type:
    """*t* without every ``?`` on it."""
    t = sure(t)
    while t is not None and is_optional(t):
        t = t[2][0]
    return t


def literal(name: str, t: Type) -> Type:
    """A value of the type *t* that is written out as the literal *name*."""
    return ("l", t, (name,))
