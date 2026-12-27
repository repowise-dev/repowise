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
STRING = _plain("String")
ERROR: Type = ("c", library_key("Error", 1), (None,))
VOID: Type = ("t", (), ())

OPTIONAL = library_key("Optional", 1)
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
REAL = frozenset({DOUBLE, _plain("Float"), _plain("CGFloat")})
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
    CALayer="CAShapeLayer CAGradientLayer CATextLayer CAMetalLayer",
)
#: The members of outside types that hold the one instance of the type.
ONE_OF_ITSELF = _words("default shared sharedInstance standard main current general")
#: The methods of outside types that give another one of the type.
LIKE_ITSELF = _words(
    "addingTimeInterval appendingPathComponent appendingPathExtension deletingLastPathComponent"
    " deletingPathExtension resizableImage resolvedColor withAlphaComponent withConfiguration"
    " withRenderingMode withSize withTintColor resizable renderingMode interpolation antialiased"
)
#: Methods of Apple's frameworks that repos give a second form with a parameter that can
#: be left out: without it their own runs.
TWICE_NAMED = _words(
    "addSubview insertSubview addArrangedSubview addChild present dismiss show push pop"
    " pushViewController popViewController popToRootViewController popToViewController setTitle"
    " setImage setBackgroundImage setAttributedTitle setViewControllers reloadData reloadSections"
    " reloadRows selectRow deselectRow scrollToRow scrollToItem scrollRectToVisible setContentOffset"
    " dequeueReusableCell register addTarget addGestureRecognizer animate addObserver"
    " removeObserver post data dataTask object set performSegue becomeFirstResponder"
    " resignFirstResponder layoutIfNeeded setNeedsLayout draw save fetch perform padding frame"
    " background overlay foregroundColor font onTapGesture onAppear sheet alert"
)


def optional(t: Type) -> Type:
    """A *t* that may be missing."""
    return t if is_optional(t) else ("c", OPTIONAL, (t,))


def is_optional(t: Type) -> bool:
    return t is not None and t[0] == "c" and t[1] == OPTIONAL


def stripped(t: Type) -> Type:
    """*t* without every ``?`` on it."""
    while t is not None and is_optional(t):
        t = t[2][0]
    return t


def literal(name: str, t: Type) -> Type:
    """A value of the type *t* that is written out as the literal *name*."""
    return ("l", t, (name,))
