// The part of Swift's standard library, of Foundation's additions to its types, of Combine and
// of XCTest that calls are typed through.
//
// A signature says what a call takes and gives, nothing more: `rethrows`, `mutating`,
// availability and most `where` clauses are left out, and a lazy or a type-erased view
// gives an array where a chain goes on from it the same way.

// -- What the language itself uses -----------------------------------------------------

public struct Any {}
public protocol AnyObject {}
public protocol Sendable {}
public protocol Copyable {}
public protocol Escapable {}
public protocol Actor: AnyObject {}
public protocol Error<Failure>: Sendable { associatedtype Failure; var localizedDescription: String { get } }
public protocol Equatable {}
public protocol Hashable: Equatable { var hashValue: Int { get }; func hash(into hasher: inout Hasher) }
public protocol Comparable: Equatable {}
public protocol Identifiable { associatedtype ID; var id: ID { get } }
public protocol CustomStringConvertible { var description: String { get } }
public protocol CustomDebugStringConvertible { var debugDescription: String { get } }
public protocol LosslessStringConvertible: CustomStringConvertible { init?(_ description: String) }
public protocol TextOutputStream { mutating func write(_ string: String) }
public protocol RawRepresentable { associatedtype RawValue; var rawValue: RawValue { get }; init?(rawValue: RawValue) }
public protocol CaseIterable { associatedtype AllCases; static var allCases: [Self] { get } }
public protocol OptionSet: SetAlgebra, RawRepresentable { init(rawValue: RawValue) }
public protocol CodingKey: CustomStringConvertible { var stringValue: String { get }; var intValue: Int? { get }; init?(stringValue: String); init?(intValue: Int) }
public protocol Encodable { func encode(to encoder: any Encoder) throws }
public protocol Decodable { init(from decoder: any Decoder) throws }
public typealias Codable = Encodable & Decodable
public protocol Strideable: Comparable { associatedtype Stride; func advanced(by n: Stride) -> Self; func distance(to other: Self) -> Stride }

public protocol ExpressibleByIntegerLiteral { associatedtype IntegerLiteralType; init(integerLiteral value: IntegerLiteralType) }
public protocol ExpressibleByFloatLiteral { associatedtype FloatLiteralType; init(floatLiteral value: FloatLiteralType) }
public protocol ExpressibleByBooleanLiteral { associatedtype BooleanLiteralType; init(booleanLiteral value: BooleanLiteralType) }
public protocol ExpressibleByNilLiteral { init(nilLiteral: ()) }
public protocol ExpressibleByUnicodeScalarLiteral { associatedtype UnicodeScalarLiteralType }
public protocol ExpressibleByExtendedGraphemeClusterLiteral: ExpressibleByUnicodeScalarLiteral { associatedtype ExtendedGraphemeClusterLiteralType }
public protocol ExpressibleByStringLiteral: ExpressibleByExtendedGraphemeClusterLiteral { associatedtype StringLiteralType; init(stringLiteral value: StringLiteralType) }
public protocol ExpressibleByStringInterpolation: ExpressibleByStringLiteral {}
public protocol ExpressibleByArrayLiteral { associatedtype ArrayLiteralElement; init(arrayLiteral elements: ArrayLiteralElement...) }
public protocol ExpressibleByDictionaryLiteral { associatedtype Key; associatedtype Value; init(dictionaryLiteral elements: (Key, Value)...) }

public struct AnyHashable: Hashable { public init<H: Hashable>(_ base: H); public var base: Any; public var description: String }
public struct Hasher { public init(); public mutating func combine<H: Hashable>(_ value: H) {}; public mutating func combine(bytes: UnsafeRawBufferPointer) {}; public func finalize() -> Int {} }
public struct ObjectIdentifier: Hashable, Comparable { public init(_ x: AnyObject); public init(_ x: Any.Type); public var hashValue: Int }
public struct Mirror { public init(reflecting subject: Any); public var children: [(label: String?, value: Any)]; public var subjectType: Any.Type }
public struct Never: Error {}

public struct Bool: Hashable, CustomStringConvertible, ExpressibleByBooleanLiteral, Codable, LosslessStringConvertible {
  public init(); public init(_ value: Bool); public init?(_ description: String)
  public mutating func toggle() {}
  public static func random() -> Bool {}
}

public enum Optional<Wrapped>: ExpressibleByNilLiteral, Hashable, Codable {
  case none
  case some(Wrapped)
  public init(_ some: Wrapped)
  public func map<U>(_ transform: (Wrapped) throws -> U) -> U? {}
  public func flatMap<U>(_ transform: (Wrapped) throws -> U?) -> U? {}
  public mutating func take() -> Wrapped? {}
  public var unsafelyUnwrapped: Wrapped { get }
}

public enum Result<Success, Failure> {
  case success(Success)
  case failure(Failure)
  public init(catching body: () throws -> Success)
  public func map<NewSuccess>(_ transform: (Success) -> NewSuccess) -> Result<NewSuccess, Failure> {}
  public func mapError<NewFailure>(_ transform: (Failure) -> NewFailure) -> Result<Success, NewFailure> {}
  public func flatMap<NewSuccess>(_ transform: (Success) -> Result<NewSuccess, Failure>) -> Result<NewSuccess, Failure> {}
  public func flatMapError<NewFailure>(_ transform: (Failure) -> Result<Success, NewFailure>) -> Result<Success, NewFailure> {}
  public func get() throws -> Success {}
}

// -- Numbers ---------------------------------------------------------------------------

public protocol AdditiveArithmetic: Equatable { static var zero: Self { get } }
public protocol Numeric: AdditiveArithmetic, ExpressibleByIntegerLiteral { init?<T: BinaryInteger>(exactly source: T); var magnitude: Self { get } }
public protocol SignedNumeric: Numeric { mutating func negate() }
public protocol BinaryInteger: Numeric, Hashable, Strideable, CustomStringConvertible {
  associatedtype Stride = Int
  init()
  init<T: BinaryInteger>(_ source: T)
  init<T: BinaryFloatingPoint>(_ source: T)
  init<T: BinaryInteger>(truncatingIfNeeded source: T)
  init<T: BinaryInteger>(clamping source: T)
  static var isSigned: Bool { get }
  var bitWidth: Int { get }
  var trailingZeroBitCount: Int { get }
  var words: [UInt] { get }
  func quotientAndRemainder(dividingBy rhs: Self) -> (quotient: Self, remainder: Self)
  func isMultiple(of other: Self) -> Bool
  func signum() -> Self
}
public protocol FixedWidthInteger: BinaryInteger, LosslessStringConvertible {
  init?<S: StringProtocol>(_ text: S, radix: Int = 10)
  init(littleEndian value: Self)
  init(bigEndian value: Self)
  init(bitPattern: UInt)
  static var bitWidth: Int { get }
  static var max: Self { get }
  static var min: Self { get }
  var nonzeroBitCount: Int { get }
  var leadingZeroBitCount: Int { get }
  var byteSwapped: Self { get }
  var bigEndian: Self { get }
  var littleEndian: Self { get }
  func addingReportingOverflow(_ rhs: Self) -> (partialValue: Self, overflow: Bool)
  func subtractingReportingOverflow(_ rhs: Self) -> (partialValue: Self, overflow: Bool)
  func multipliedReportingOverflow(by rhs: Self) -> (partialValue: Self, overflow: Bool)
  func multipliedFullWidth(by other: Self) -> (high: Self, low: Self)
  func dividingFullWidth(_ dividend: (high: Self, low: Self)) -> (quotient: Self, remainder: Self)
  static func random(in range: Range<Self>) -> Self
  static func random(in range: ClosedRange<Self>) -> Self
  static func random<G: RandomNumberGenerator>(in range: Range<Self>, using generator: inout G) -> Self
}
public protocol SignedInteger: BinaryInteger, SignedNumeric {}
public protocol UnsignedInteger: BinaryInteger {}
public protocol FloatingPoint: SignedNumeric, Strideable, Hashable {
  associatedtype Stride = Self
  init<T: BinaryInteger>(_ value: T)
  static var infinity: Self { get }
  static var nan: Self { get }
  static var pi: Self { get }
  var isNaN: Bool { get }
  var isFinite: Bool { get }
  var isInfinite: Bool { get }
  func rounded() -> Self
  func rounded(_ rule: FloatingPointRoundingRule) -> Self
  mutating func round()
  mutating func round(_ rule: FloatingPointRoundingRule)
  func squareRoot() -> Self
  func truncatingRemainder(dividingBy other: Self) -> Self
}
public protocol BinaryFloatingPoint: FloatingPoint, ExpressibleByFloatLiteral { init<T: BinaryFloatingPoint>(_ value: T) }
public enum FloatingPointRoundingRule { case up; case down; case towardZero; case awayFromZero; case toNearestOrEven; case toNearestOrAwayFromZero }
public struct Int: FixedWidthInteger, SignedInteger, Codable {}
public struct Int8: FixedWidthInteger, SignedInteger, Codable {}
public struct Int16: FixedWidthInteger, SignedInteger, Codable {}
public struct Int32: FixedWidthInteger, SignedInteger, Codable {}
public struct Int64: FixedWidthInteger, SignedInteger, Codable {}
public struct UInt: FixedWidthInteger, UnsignedInteger, Codable {}
public struct UInt8: FixedWidthInteger, UnsignedInteger, Codable { public init(ascii v: Unicode.Scalar) }
public struct UInt16: FixedWidthInteger, UnsignedInteger, Codable {}
public struct UInt32: FixedWidthInteger, UnsignedInteger, Codable {}
public struct UInt64: FixedWidthInteger, UnsignedInteger, Codable {}
public struct Double: BinaryFloatingPoint, LosslessStringConvertible, Codable { public init(); public init?<S: StringProtocol>(_ text: S); public var description: String { get } }
public struct Float: BinaryFloatingPoint, LosslessStringConvertible, Codable { public init(); public init?<S: StringProtocol>(_ text: S); public var description: String { get } }
public struct CGFloat: BinaryFloatingPoint, Codable { public init() }
public typealias TimeInterval = Double
public typealias NSInteger = Int
public typealias NSUInteger = UInt
public protocol RandomNumberGenerator { mutating func next() -> UInt64 }
public struct SystemRandomNumberGenerator: RandomNumberGenerator { public init() }

// -- Sequences and collections ---------------------------------------------------------

public protocol IteratorProtocol<Element> { associatedtype Element; mutating func next() -> Element? }

public protocol Sequence<Element> {
  associatedtype Element where Iterator.Element == Element
  associatedtype Iterator: IteratorProtocol
  func makeIterator() -> Iterator
  var underestimatedCount: Int { get }
  func withContiguousStorageIfAvailable<R>(_ body: (UnsafeBufferPointer<Element>) throws -> R) -> R?
}
extension Sequence {
  public func map<T>(_ transform: (Element) throws -> T) -> [T] {}
  public func flatMap<S: Sequence>(_ transform: (Element) throws -> S) -> [S.Element] {}
  public func flatMap<R>(_ transform: (Element) throws -> R?) -> [R] {}
  public func compactMap<R>(_ transform: (Element) throws -> R?) -> [R] {}
  public func filter(_ isIncluded: (Element) throws -> Bool) -> [Element] {}
  public func forEach(_ body: (Element) throws -> Void) {}
  public func reduce<R>(_ initialResult: R, _ nextPartialResult: (R, Element) throws -> R) -> R {}
  public func reduce<R>(into initialResult: R, _ updateAccumulatingResult: (inout R, Element) throws -> ()) -> R {}
  public func first(where predicate: (Element) throws -> Bool) -> Element? {}
  public func contains(where predicate: (Element) throws -> Bool) -> Bool {}
  public func contains(_ element: Element) -> Bool {}
  public func allSatisfy(_ predicate: (Element) throws -> Bool) -> Bool {}
  public func count(where predicate: (Element) throws -> Bool) -> Int {}
  public func enumerated() -> EnumeratedSequence<Self> {}
  public func reversed() -> [Element] {}
  public func sorted() -> [Element] {}
  public func sorted(by areInIncreasingOrder: (Element, Element) throws -> Bool) -> [Element] {}
  public func shuffled() -> [Element] {}
  public func min() -> Element? {}
  public func max() -> Element? {}
  public func min(by areInIncreasingOrder: (Element, Element) throws -> Bool) -> Element? {}
  public func max(by areInIncreasingOrder: (Element, Element) throws -> Bool) -> Element? {}
  public func joined() -> FlattenSequence<Self> {}
  public func joined<S: Sequence>(separator: S) -> JoinedSequence<Self> {}
  public func joined(separator: String = "") -> String {}
  public func elementsEqual<S: Sequence>(_ other: S) -> Bool {}
  public func elementsEqual<S: Sequence>(_ other: S, by areEquivalent: (Element, S.Element) throws -> Bool) -> Bool {}
  public func starts<S: Sequence>(with possiblePrefix: S) -> Bool {}
  public func lexicographicallyPrecedes<S: Sequence>(_ other: S) -> Bool {}
  public func dropFirst(_ k: Int = 1) -> DropFirstSequence<Self> {}
  public func dropLast(_ k: Int = 1) -> [Element] {}
  public func prefix(_ maxLength: Int) -> PrefixSequence<Self> {}
  public func suffix(_ maxLength: Int) -> [Element] {}
  public func prefix(while predicate: (Element) throws -> Bool) -> [Element] {}
  public func drop(while predicate: (Element) throws -> Bool) -> DropWhileSequence<Self> {}
  public func split(separator: Element, maxSplits: Int = 1, omittingEmptySubsequences: Bool = true) -> [ArraySlice<Element>] {}
  public func split(maxSplits: Int = 1, omittingEmptySubsequences: Bool = true, whereSeparator isSeparator: (Element) throws -> Bool) -> [ArraySlice<Element>] {}
  public var lazy: LazySequence<Self> { get }
}

public protocol Collection<Element>: Sequence {
  associatedtype Index: Comparable
  associatedtype SubSequence: Collection
  associatedtype Indices: Collection = DefaultIndices<Self>
  var startIndex: Index { get }
  var endIndex: Index { get }
  var indices: Indices { get }
  var isEmpty: Bool { get }
  var count: Int { get }
  subscript(position: Index) -> Element { get }
  subscript(bounds: Range<Index>) -> SubSequence { get }
  func index(after i: Index) -> Index
  func formIndex(after i: inout Index)
  func index(_ i: Index, offsetBy distance: Int) -> Index
  func index(_ i: Index, offsetBy distance: Int, limitedBy limit: Index) -> Index?
  func distance(from start: Index, to end: Index) -> Int
}
extension Collection {
  public var first: Element? { get }
  public func firstIndex(of element: Element) -> Index? {}
  public func firstIndex(where predicate: (Element) throws -> Bool) -> Index? {}
  public func index(of element: Element) -> Index? {}
  public func index(where predicate: (Element) throws -> Bool) -> Index? {}
  public func dropFirst(_ k: Int = 1) -> SubSequence {}
  public func dropLast(_ k: Int = 1) -> SubSequence {}
  public func prefix(_ maxLength: Int) -> SubSequence {}
  public func suffix(_ maxLength: Int) -> SubSequence {}
  public func prefix(while predicate: (Element) throws -> Bool) -> SubSequence {}
  public func drop(while predicate: (Element) throws -> Bool) -> SubSequence {}
  public func prefix(upTo end: Index) -> SubSequence {}
  public func prefix(through position: Index) -> SubSequence {}
  public func suffix(from start: Index) -> SubSequence {}
  public func split(separator: Element, maxSplits: Int = 1, omittingEmptySubsequences: Bool = true) -> [SubSequence] {}
  public func split(maxSplits: Int = 1, omittingEmptySubsequences: Bool = true, whereSeparator isSeparator: (Element) throws -> Bool) -> [SubSequence] {}
  public func randomElement() -> Element? {}
  public mutating func popFirst() -> Element? {}
  public mutating func removeFirst() -> Element {}
  public mutating func removeFirst(_ k: Int) {}
  public subscript(bounds: ClosedRange<Index>) -> SubSequence { get }
  public subscript(bounds: PartialRangeFrom<Index>) -> SubSequence { get }
  public subscript(bounds: PartialRangeUpTo<Index>) -> SubSequence { get }
  public subscript(bounds: PartialRangeThrough<Index>) -> SubSequence { get }
  public subscript(x: UnboundedRange) -> SubSequence { get }
}
public protocol BidirectionalCollection<Element>: Collection {
  func index(before i: Index) -> Index
  func formIndex(before i: inout Index)
}
extension BidirectionalCollection {
  public var last: Element? { get }
  public func last(where predicate: (Element) throws -> Bool) -> Element? {}
  public func lastIndex(of element: Element) -> Index? {}
  public func lastIndex(where predicate: (Element) throws -> Bool) -> Index? {}
  public func reversed() -> ReversedCollection<Self> {}
  public mutating func popLast() -> Element? {}
  public mutating func removeLast() -> Element {}
  public mutating func removeLast(_ k: Int) {}
}
public protocol RandomAccessCollection<Element>: BidirectionalCollection {}
public protocol MutableCollection<Element>: Collection { mutating func swapAt(_ i: Index, _ j: Index) }
extension MutableCollection {
  public mutating func sort() {}
  public mutating func sort(by areInIncreasingOrder: (Element, Element) throws -> Bool) {}
  public mutating func reverse() {}
  public mutating func shuffle() {}
  public mutating func partition(by belongsInSecondPartition: (Element) throws -> Bool) -> Index {}
  public mutating func withContiguousMutableStorageIfAvailable<R>(_ body: (inout UnsafeMutableBufferPointer<Element>) throws -> R) -> R? {}
}
public protocol RangeReplaceableCollection<Element>: Collection {
  init()
  init(repeating repeatedValue: Element, count: Int)
  init<S: Sequence>(_ elements: S) where S.Element == Element
  mutating func replaceSubrange<C: Collection>(_ subrange: Range<Index>, with newElements: C)
  mutating func reserveCapacity(_ n: Int)
  mutating func append(_ newElement: Element)
  mutating func append<S: Sequence>(contentsOf newElements: S)
  mutating func insert(_ newElement: Element, at i: Index)
  mutating func insert<C: Collection>(contentsOf newElements: C, at i: Index)
  mutating func remove(at i: Index) -> Element
  mutating func removeSubrange(_ bounds: Range<Index>)
  mutating func removeSubrange(_ bounds: ClosedRange<Index>)
  mutating func removeAll(keepingCapacity keepCapacity: Bool = false)
  mutating func removeAll(where shouldBeRemoved: (Element) throws -> Bool)
}

public struct IndexingIterator<Elements: Collection>: IteratorProtocol { public typealias Element = Elements.Element }
public struct AnyIterator<Element>: IteratorProtocol, Sequence { public typealias Iterator = AnyIterator<Element>; public init(_ body: @escaping () -> Element?); public init<I: IteratorProtocol>(_ base: I) where I.Element == Element }
public struct AnySequence<Element>: Sequence { public typealias Iterator = AnyIterator<Element>; public init<S: Sequence>(_ base: S) where S.Element == Element; public init<I: IteratorProtocol>(_ makeUnderlyingIterator: @escaping () -> I) }
public struct AnyCollection<Element>: Collection { public typealias Index = AnyIndex; public typealias SubSequence = AnyCollection<Element>; public typealias Iterator = AnyIterator<Element>; public init<C: Collection>(_ base: C) where C.Element == Element }
public struct AnyIndex: Comparable {}
public struct EnumeratedSequence<Base: Sequence>: Sequence { public typealias Element = (offset: Int, element: Base.Element); public typealias Iterator = AnyIterator<Element> }
public struct FlattenSequence<Base: Sequence>: Collection {
  public typealias Element = Base.Element.Element
  public struct Index: Comparable {}
  public typealias SubSequence = Slice<FlattenSequence<Base>>
  public typealias Iterator = AnyIterator<Base.Element.Element>
}
public struct JoinedSequence<Base: Sequence>: Sequence { public typealias Element = Base.Element.Element; public typealias Iterator = AnyIterator<Base.Element.Element> }
public struct DropFirstSequence<Base: Sequence>: Sequence { public typealias Element = Base.Element; public typealias Iterator = Base.Iterator }
public struct DropWhileSequence<Base: Sequence>: Sequence { public typealias Element = Base.Element; public typealias Iterator = AnyIterator<Base.Element> }
public struct PrefixSequence<Base: Sequence>: Sequence { public typealias Element = Base.Element; public typealias Iterator = AnyIterator<Base.Element> }
public struct UnfoldSequence<Element, State>: Sequence, IteratorProtocol { public typealias Iterator = UnfoldSequence<Element, State> }
public typealias UnfoldFirstSequence<T> = UnfoldSequence<T, (T?, Bool)>
public struct DefaultIndices<Elements: Collection>: BidirectionalCollection {
  public typealias Element = Elements.Index
  public typealias Index = Elements.Index
  public typealias Indices = DefaultIndices<Elements>
  public typealias SubSequence = DefaultIndices<Elements>
  public typealias Iterator = IndexingIterator<DefaultIndices<Elements>>
}
public struct LazySequence<Base: Sequence>: Collection {
  public typealias Element = Base.Element
  public typealias Index = Base.Index
  public typealias Indices = Base.Indices
  public typealias SubSequence = LazySequence<Base.SubSequence>
  public func map<U>(_ transform: @escaping (Element) -> U) -> LazySequence<[U]> {}
  public func filter(_ isIncluded: @escaping (Element) -> Bool) -> LazySequence<Base> {}
  public func compactMap<U>(_ transform: @escaping (Element) -> U?) -> LazySequence<[U]> {}
  public func flatMap<S: Sequence>(_ transform: @escaping (Element) -> S) -> LazySequence<[S.Element]> {}
  public func reversed() -> LazySequence<[Element]> {}
}
public struct ReversedCollection<Base: BidirectionalCollection>: BidirectionalCollection {
  public typealias Element = Base.Element
  public typealias SubSequence = ReversedCollection<Base.SubSequence>
  public struct Index: Comparable { public var base: Base.Index; public init(_ base: Base.Index) }
  public func reversed() -> Base {}
}
public struct Zip2Sequence<Sequence1: Sequence, Sequence2: Sequence>: Sequence { public typealias Element = (Sequence1.Element, Sequence2.Element); public typealias Iterator = AnyIterator<Element> }
public struct Repeated<Element>: RandomAccessCollection { public typealias Index = Int; public typealias Indices = Range<Int>; public typealias SubSequence = Slice<Repeated<Element>>; public let repeatedValue: Element }
public struct CollectionOfOne<Element>: RandomAccessCollection { public typealias Index = Int; public typealias Indices = Range<Int>; public typealias SubSequence = Slice<CollectionOfOne<Element>>; public init(_ element: Element) }
public struct EmptyCollection<Element>: RandomAccessCollection { public typealias Index = Int; public typealias Indices = Range<Int>; public typealias SubSequence = EmptyCollection<Element>; public init() }

public struct Array<Element>: RandomAccessCollection, MutableCollection, RangeReplaceableCollection, ExpressibleByArrayLiteral, CustomStringConvertible, Hashable, Codable {
  public typealias Index = Int
  public typealias Indices = Range<Int>
  public typealias SubSequence = ArraySlice<Element>
  public typealias Iterator = IndexingIterator<[Element]>
  public typealias ArrayLiteralElement = Element
  public init()
  public init<S: Sequence>(_ s: S) where S.Element == Element
  public init(repeating repeatedValue: Element, count: Int)
  public init(unsafeUninitializedCapacity: Int, initializingWith initializer: (inout UnsafeMutableBufferPointer<Element>, inout Int) throws -> Void)
  public var capacity: Int { get }
  public func withUnsafeBufferPointer<R>(_ body: (UnsafeBufferPointer<Element>) throws -> R) -> R {}
  public mutating func withUnsafeMutableBufferPointer<R>(_ body: (inout UnsafeMutableBufferPointer<Element>) throws -> R) -> R {}
  public func withUnsafeBytes<R>(_ body: (UnsafeRawBufferPointer) throws -> R) -> R {}
  public mutating func withUnsafeMutableBytes<R>(_ body: (UnsafeMutableRawBufferPointer) throws -> R) -> R {}
}
public struct ArraySlice<Element>: RandomAccessCollection, MutableCollection, RangeReplaceableCollection, ExpressibleByArrayLiteral, Hashable, Codable {
  public typealias Index = Int
  public typealias Indices = Range<Int>
  public typealias SubSequence = ArraySlice<Element>
  public typealias Iterator = IndexingIterator<ArraySlice<Element>>
  public typealias ArrayLiteralElement = Element
  public func withUnsafeBufferPointer<R>(_ body: (UnsafeBufferPointer<Element>) throws -> R) -> R {}
}
public struct ContiguousArray<Element>: RandomAccessCollection, MutableCollection, RangeReplaceableCollection, ExpressibleByArrayLiteral, Hashable, Codable {
  public typealias Index = Int
  public typealias Indices = Range<Int>
  public typealias SubSequence = ArraySlice<Element>
  public typealias Iterator = IndexingIterator<ContiguousArray<Element>>
  public typealias ArrayLiteralElement = Element
  public func withUnsafeBufferPointer<R>(_ body: (UnsafeBufferPointer<Element>) throws -> R) -> R {}
  public mutating func withUnsafeMutableBufferPointer<R>(_ body: (inout UnsafeMutableBufferPointer<Element>) throws -> R) -> R {}
}
public struct Slice<Base: Collection>: Collection {
  public typealias Element = Base.Element
  public typealias Index = Base.Index
  public typealias Indices = Base.Indices
  public typealias SubSequence = Slice<Base>
  public typealias Iterator = IndexingIterator<Slice<Base>>
  public init(base: Base, bounds: Range<Base.Index>)
  public var base: Base { get }
}

public protocol SetAlgebra: Equatable, ExpressibleByArrayLiteral {
  associatedtype Element
  init()
  init<S: Sequence>(_ sequence: S)
  var isEmpty: Bool { get }
  func contains(_ member: Element) -> Bool
  func union(_ other: Self) -> Self
  func intersection(_ other: Self) -> Self
  func symmetricDifference(_ other: Self) -> Self
  func subtracting(_ other: Self) -> Self
  mutating func insert(_ newMember: Element) -> (inserted: Bool, memberAfterInsert: Element)
  mutating func remove(_ member: Element) -> Element?
  mutating func update(with newMember: Element) -> Element?
  mutating func formUnion(_ other: Self)
  mutating func formIntersection(_ other: Self)
  mutating func formSymmetricDifference(_ other: Self)
  mutating func subtract(_ other: Self)
  func isSubset(of other: Self) -> Bool
  func isSuperset(of other: Self) -> Bool
  func isDisjoint(with other: Self) -> Bool
}
extension OptionSet { public typealias Element = Self }
public struct Set<Element>: Collection, SetAlgebra, Hashable, Codable, ExpressibleByArrayLiteral {
  public struct Index: Comparable {}
  public typealias SubSequence = Slice<Set<Element>>
  public typealias Iterator = IndexingIterator<Set<Element>>
  public typealias ArrayLiteralElement = Element
  public init()
  public init<S: Sequence>(_ sequence: S) where S.Element == Element
  public init(minimumCapacity: Int)
  public var capacity: Int { get }
  public mutating func reserveCapacity(_ minimumCapacity: Int) {}
  public func contains(_ member: Element) -> Bool {}
  public func filter(_ isIncluded: (Element) throws -> Bool) -> Set<Element> {}
  public mutating func insert(_ newMember: Element) -> (inserted: Bool, memberAfterInsert: Element) {}
  public mutating func update(with newMember: Element) -> Element? {}
  public mutating func remove(_ member: Element) -> Element? {}
  public mutating func remove(at position: Index) -> Element {}
  public mutating func removeAll(keepingCapacity keepCapacity: Bool = false) {}
  public func union<S: Sequence>(_ other: S) -> Set<Element> {}
  public func intersection<S: Sequence>(_ other: S) -> Set<Element> {}
  public func subtracting<S: Sequence>(_ other: S) -> Set<Element> {}
  public func symmetricDifference<S: Sequence>(_ other: S) -> Set<Element> {}
  public mutating func formUnion<S: Sequence>(_ other: S) {}
  public mutating func formIntersection<S: Sequence>(_ other: S) {}
  public mutating func subtract<S: Sequence>(_ other: S) {}
  public func isSubset<S: Sequence>(of possibleSuperset: S) -> Bool {}
  public func isSuperset<S: Sequence>(of possibleSubset: S) -> Bool {}
  public func isDisjoint<S: Sequence>(with other: S) -> Bool {}
}
public struct Dictionary<Key, Value>: Collection, ExpressibleByDictionaryLiteral, Hashable, Codable {
  public typealias Element = (key: Key, value: Value)
  public struct Index: Comparable {}
  public typealias SubSequence = Slice<Dictionary<Key, Value>>
  public typealias Iterator = IndexingIterator<Dictionary<Key, Value>>
  public struct Keys: Collection, Equatable, CustomStringConvertible {
    public typealias Element = Key
    public typealias Index = Dictionary<Key, Value>.Index
    public typealias SubSequence = Slice<Dictionary<Key, Value>.Keys>
    public typealias Iterator = IndexingIterator<Dictionary<Key, Value>.Keys>
  }
  public struct Values: MutableCollection, CustomStringConvertible {
    public typealias Element = Value
    public typealias Index = Dictionary<Key, Value>.Index
    public typealias SubSequence = Slice<Dictionary<Key, Value>.Values>
    public typealias Iterator = IndexingIterator<Dictionary<Key, Value>.Values>
  }
  public init()
  public init(minimumCapacity: Int)
  public init<S: Sequence>(uniqueKeysWithValues keysAndValues: S) where S.Element == (Key, Value)
  public init<S: Sequence>(_ keysAndValues: S, uniquingKeysWith combine: (Value, Value) throws -> Value) where S.Element == (Key, Value)
  public init<S: Sequence>(grouping values: S, by keyForValue: (S.Element) throws -> Key) where Value == [S.Element]
  public var capacity: Int { get }
  public var keys: Dictionary<Key, Value>.Keys { get }
  public var values: Dictionary<Key, Value>.Values { get }
  public subscript(key: Key) -> Value? { get }
  public subscript(key: Key, default defaultValue: @autoclosure () -> Value) -> Value { get }
  public func index(forKey key: Key) -> Index? {}
  public func filter(_ isIncluded: (Element) throws -> Bool) -> [Key: Value] {}
  public func mapValues<T>(_ transform: (Value) throws -> T) -> [Key: T] {}
  public func compactMapValues<T>(_ transform: (Value) throws -> T?) -> [Key: T] {}
  public mutating func updateValue(_ value: Value, forKey key: Key) -> Value? {}
  public mutating func removeValue(forKey key: Key) -> Value? {}
  public mutating func remove(at index: Index) -> Element {}
  public mutating func removeAll(keepingCapacity keepCapacity: Bool = false) {}
  public mutating func reserveCapacity(_ minimumCapacity: Int) {}
  public mutating func merge(_ other: [Key: Value], uniquingKeysWith combine: (Value, Value) throws -> Value) {}
  public mutating func merge<S: Sequence>(_ other: S, uniquingKeysWith combine: (Value, Value) throws -> Value) {}
  public func merging(_ other: [Key: Value], uniquingKeysWith combine: (Value, Value) throws -> Value) -> [Key: Value] {}
  public func merging<S: Sequence>(_ other: S, uniquingKeysWith combine: (Value, Value) throws -> Value) -> [Key: Value] {}
}

public protocol RangeExpression<Bound> { associatedtype Bound: Comparable; func contains(_ element: Bound) -> Bool; func relative<C: Collection>(to collection: C) -> Range<Bound> }
public struct Range<Bound>: RandomAccessCollection, RangeExpression {
  public typealias Element = Bound
  public typealias Index = Bound
  public typealias Indices = Range<Bound>
  public typealias SubSequence = Range<Bound>
  public typealias Iterator = IndexingIterator<Range<Bound>>
  public let lowerBound: Bound
  public let upperBound: Bound
  public init(uncheckedBounds bounds: (lower: Bound, upper: Bound))
  public init(_ other: ClosedRange<Bound>)
  public init(_ other: Range<Bound>)
  public func contains(_ element: Bound) -> Bool {}
  public func overlaps(_ other: Range<Bound>) -> Bool {}
  public func clamped(to limits: Range<Bound>) -> Range<Bound> {}
}
public struct ClosedRange<Bound>: RandomAccessCollection, RangeExpression {
  public typealias Element = Bound
  public typealias Index = Bound
  public typealias SubSequence = Slice<ClosedRange<Bound>>
  public typealias Iterator = IndexingIterator<ClosedRange<Bound>>
  public let lowerBound: Bound
  public let upperBound: Bound
  public init(uncheckedBounds bounds: (lower: Bound, upper: Bound))
  public func contains(_ element: Bound) -> Bool {}
  public func overlaps(_ other: ClosedRange<Bound>) -> Bool {}
  public func clamped(to limits: ClosedRange<Bound>) -> ClosedRange<Bound> {}
}
public typealias CountableRange<Bound> = Range<Bound>
public typealias CountableClosedRange<Bound> = ClosedRange<Bound>
public struct PartialRangeFrom<Bound>: RangeExpression, Sequence { public typealias Element = Bound; public typealias Iterator = AnyIterator<Bound>; public let lowerBound: Bound }
public struct PartialRangeUpTo<Bound>: RangeExpression { public let upperBound: Bound }
public struct PartialRangeThrough<Bound>: RangeExpression { public let upperBound: Bound }
public struct StrideTo<Element>: Sequence { public typealias Iterator = AnyIterator<Element> }
public struct StrideThrough<Element>: Sequence { public typealias Iterator = AnyIterator<Element> }

// -- Text ------------------------------------------------------------------------------

public enum Unicode {
  public struct Scalar: Hashable, Comparable, CustomStringConvertible { public var value: UInt32 { get }; public var isASCII: Bool { get }; public var properties: Properties { get }; public var utf8: Unicode.Scalar.UTF8View { get }; public var utf16: Unicode.Scalar.UTF16View { get }; public struct UTF8View: RandomAccessCollection { public typealias Element = UInt8; public typealias Index = Int; public typealias Indices = Range<Int>; public typealias SubSequence = Slice<Unicode.Scalar.UTF8View>; public typealias Iterator = IndexingIterator<Unicode.Scalar.UTF8View> }; public struct UTF16View: RandomAccessCollection { public typealias Element = UInt16; public typealias Index = Int; public typealias Indices = Range<Int>; public typealias SubSequence = Slice<Unicode.Scalar.UTF16View>; public typealias Iterator = IndexingIterator<Unicode.Scalar.UTF16View> }; public init?(_ v: UInt32); public init(_ v: UInt8) }
  public struct Properties { public var isAlphabetic: Bool { get }; public var isWhitespace: Bool { get }; public var isEmoji: Bool { get }; public var name: String? { get } }
  public enum UTF8 {}
  public enum UTF16 {}
  public enum ASCII {}
}
public typealias UnicodeScalar = Unicode.Scalar
public typealias UTF8 = Unicode.UTF8
public typealias UTF16 = Unicode.UTF16

public protocol StringProtocol: BidirectionalCollection, Hashable, Comparable, CustomStringConvertible, ExpressibleByStringInterpolation, TextOutputStream {
  associatedtype Element = Character
  associatedtype Index = String.Index
  associatedtype SubSequence = Substring
  var utf8: String.UTF8View { get }
  var utf16: String.UTF16View { get }
  var unicodeScalars: String.UnicodeScalarView { get }
  func hasPrefix(_ prefix: String) -> Bool
  func hasSuffix(_ suffix: String) -> Bool
  func lowercased() -> String
  func uppercased() -> String
}
extension StringProtocol {
  public func hasPrefix<P: StringProtocol>(_ prefix: P) -> Bool {}
  public func hasSuffix<S: StringProtocol>(_ suffix: S) -> Bool {}
  public func contains<T: StringProtocol>(_ other: T) -> Bool {}
  public func range<T: StringProtocol>(of aString: T, options mask: String.CompareOptions = [], range searchRange: Range<String.Index>? = nil, locale: Locale? = nil) -> Range<String.Index>? {}
  public func replacingOccurrences<T: StringProtocol, R: StringProtocol>(of target: T, with replacement: R, options: String.CompareOptions = [], range searchRange: Range<String.Index>? = nil) -> String {}
  public func replacingCharacters<T: StringProtocol>(in range: Range<String.Index>, with replacement: T) -> String {}
  public func trimmingCharacters(in set: CharacterSet) -> String {}
  public func components<T: StringProtocol>(separatedBy separator: T) -> [String] {}
  public func components(separatedBy separator: CharacterSet) -> [String] {}
  public func addingPercentEncoding(withAllowedCharacters allowedCharacters: CharacterSet) -> String? {}
  public var removingPercentEncoding: String? { get }
  public var capitalized: String { get }
  public func padding<T: StringProtocol>(toLength newLength: Int, withPad padString: T, startingAt padIndex: Int) -> String {}
  public func data(using encoding: String.Encoding, allowLossyConversion: Bool = false) -> Data? {}
  public func compare<T: StringProtocol>(_ aString: T, options mask: String.CompareOptions = [], range: Range<String.Index>? = nil, locale: Locale? = nil) -> ComparisonResult {}
  public func caseInsensitiveCompare<T: StringProtocol>(_ aString: T) -> ComparisonResult {}
  public func write(toFile path: String, atomically useAuxiliaryFile: Bool, encoding enc: String.Encoding) throws {}
  public func write(to url: URL, atomically useAuxiliaryFile: Bool, encoding enc: String.Encoding) throws {}
  public func enumerateLines(invoking body: @escaping (String, inout Bool) -> Void) {}
  public func appending<T: StringProtocol>(_ aString: T) -> String {}
  public func appendingFormat<T: StringProtocol>(_ format: T, _ arguments: Any...) -> String {}
  public func capitalized(with locale: Locale?) -> String {}
  public func lowercased(with locale: Locale?) -> String {}
  public func uppercased(with locale: Locale?) -> String {}
  public var localizedCapitalized: String { get }
  public var localizedLowercase: String { get }
  public var localizedUppercase: String { get }
  public func folding(options: String.CompareOptions = [], locale: Locale?) -> String {}
  public func applyingTransform(_ transform: StringTransform, reverse: Bool) -> String? {}
  public func rangeOfCharacter(from aSet: CharacterSet, options mask: String.CompareOptions = [], range aRange: Range<String.Index>? = nil) -> Range<String.Index>? {}
  public func lineRange<R: RangeExpression>(for aRange: R) -> Range<String.Index> {}
  public func paragraphRange<R: RangeExpression>(for aRange: R) -> Range<String.Index> {}
  public func lengthOfBytes(using encoding: String.Encoding) -> Int {}
  public func localizedCompare<T: StringProtocol>(_ aString: T) -> ComparisonResult {}
  public func localizedCaseInsensitiveCompare<T: StringProtocol>(_ aString: T) -> ComparisonResult {}
  public func localizedStandardCompare<T: StringProtocol>(_ string: T) -> ComparisonResult {}
  public func localizedCaseInsensitiveContains<T: StringProtocol>(_ other: T) -> Bool {}
  public func localizedStandardContains<T: StringProtocol>(_ string: T) -> Bool {}
}
public struct String: StringProtocol, RangeReplaceableCollection, LosslessStringConvertible, Codable {
  public typealias Element = Character
  public typealias SubSequence = Substring
  public typealias Iterator = IndexingIterator<String>
  public struct Index: Comparable { public func utf16Offset<S: StringProtocol>(in s: S) -> Int {}; public init(utf16Offset offset: Int, in s: String); public func samePosition(in other: String.UTF8View) -> String.Index? {} }
  public struct UTF8View: BidirectionalCollection { public typealias Element = UInt8; public typealias Index = String.Index; public typealias SubSequence = Substring.UTF8View; public typealias Iterator = IndexingIterator<String.UTF8View> }
  public struct UTF16View: BidirectionalCollection { public typealias Element = UInt16; public typealias Index = String.Index; public typealias SubSequence = Substring.UTF16View; public typealias Iterator = IndexingIterator<String.UTF16View> }
  public struct UnicodeScalarView: BidirectionalCollection, RangeReplaceableCollection { public typealias Element = Unicode.Scalar; public typealias Index = String.Index; public typealias SubSequence = Substring.UnicodeScalarView; public typealias Iterator = IndexingIterator<String.UnicodeScalarView> }
  public func hasPrefix(_ prefix: String) -> Bool {}
  public func hasSuffix(_ suffix: String) -> Bool {}
  public func lowercased() -> String {}
  public func uppercased() -> String {}
  public init()
  public init(_ other: String)
  public init(_ c: Character)
  public init(_ c: Unicode.Scalar)
  public init(_ s: Substring)
  public init(_ s: String.UnicodeScalarView)
  public init<S: Sequence>(_ characters: S)
  public init<T: LosslessStringConvertible>(_ value: T)
  public init<T: BinaryInteger>(_ value: T, radix: Int = 10, uppercase: Bool = false)
  public init<S>(describing instance: S)
  public init<S>(reflecting subject: S)
  public init(repeating repeatedValue: String, count: Int)
  public init(repeating repeatedValue: Character, count: Int)
  public init<C: Collection>(decoding codeUnits: C, as sourceEncoding: Any.Type)
  public init(cString nullTerminatedUTF8: UnsafePointer<CChar>)
  public init?(validatingUTF8 cString: UnsafePointer<CChar>)
  public init(format: String, _ arguments: Any...)
  public init(format: String, arguments: [Any])
  public init?(data: Data, encoding: String.Encoding)
  public init<S: Sequence>(bytes: S, encoding: String.Encoding)
  public init(contentsOf url: URL, encoding enc: String.Encoding = .utf8) throws
  public init(contentsOfFile path: String, encoding enc: String.Encoding = .utf8) throws
  public init(unsafeUninitializedCapacity capacity: Int, initializingUTF8With initializer: (UnsafeMutableBufferPointer<UInt8>) throws -> Int)
  public init(localized: String)
  public mutating func append(_ other: String) {}
  public mutating func append(_ c: Character) {}
  public mutating func append(contentsOf newElements: String) {}
  public mutating func append(contentsOf newElements: Substring) {}
  public mutating func withUTF8<R>(_ body: (UnsafeBufferPointer<UInt8>) throws -> R) -> R {}
  public func withCString<R>(_ body: (UnsafePointer<CChar>) throws -> R) -> R {}
}
public struct Substring: StringProtocol, RangeReplaceableCollection {
  public typealias Element = Character
  public typealias Index = String.Index
  public typealias SubSequence = Substring
  public typealias Iterator = IndexingIterator<Substring>
  public struct UTF8View: BidirectionalCollection { public typealias Element = UInt8; public typealias Index = String.Index; public typealias SubSequence = Substring.UTF8View; public typealias Iterator = IndexingIterator<Substring.UTF8View> }
  public struct UTF16View: BidirectionalCollection { public typealias Element = UInt16; public typealias Index = String.Index; public typealias SubSequence = Substring.UTF16View; public typealias Iterator = IndexingIterator<Substring.UTF16View> }
  public struct UnicodeScalarView: BidirectionalCollection, RangeReplaceableCollection { public typealias Element = Unicode.Scalar; public typealias Index = String.Index; public typealias SubSequence = Substring.UnicodeScalarView; public typealias Iterator = IndexingIterator<Substring.UnicodeScalarView> }
  public var utf8: Substring.UTF8View { get }
  public var utf16: Substring.UTF16View { get }
  public var unicodeScalars: Substring.UnicodeScalarView { get }
  public init()
  public init<S: Sequence>(_ elements: S)
  public var base: String { get }
}
public struct StaticString: ExpressibleByStringLiteral, CustomStringConvertible {}
public struct Character: Hashable, Comparable, CustomStringConvertible, LosslessStringConvertible, ExpressibleByExtendedGraphemeClusterLiteral {
  public init(_ content: Unicode.Scalar)
  public init(_ s: String)
  public var unicodeScalars: String.UnicodeScalarView { get }
  public var utf8: String.UTF8View { get }
  public var asciiValue: UInt8? { get }
  public var isWhitespace: Bool { get }
  public var isNewline: Bool { get }
  public var isNumber: Bool { get }
  public var isLetter: Bool { get }
  public var isPunctuation: Bool { get }
  public var isUppercase: Bool { get }
  public var isLowercase: Bool { get }
  public var isHexDigit: Bool { get }
  public var isASCII: Bool { get }
  public var isSymbol: Bool { get }
  public var isWholeNumber: Bool { get }
  public var hexDigitValue: Int? { get }
  public var wholeNumberValue: Int? { get }
  public func lowercased() -> String {}
  public func uppercased() -> String {}
}
public typealias CChar = Int8
public typealias CInt = Int32

// -- Memory ----------------------------------------------------------------------------

public struct UnsafePointer<Pointee>: Hashable, Strideable { public typealias Stride = Int; public var pointee: Pointee { get }; public init(_ other: UnsafeMutablePointer<Pointee>); public subscript(i: Int) -> Pointee { get }; public func withMemoryRebound<T, R>(to type: T.Type, capacity count: Int, _ body: (UnsafePointer<T>) throws -> R) -> R {}; public func successor() -> UnsafePointer<Pointee> {}; public func predecessor() -> UnsafePointer<Pointee> {} }
public struct UnsafeMutablePointer<Pointee>: Hashable, Strideable {
  public var pointee: Pointee { get }
  public init(mutating other: UnsafePointer<Pointee>)
  public static func allocate(capacity count: Int) -> UnsafeMutablePointer<Pointee> {}
  public func deallocate() {}
  public func initialize(to value: Pointee) {}
  public func initialize(repeating repeatedValue: Pointee, count: Int) {}
  public func initialize(from source: UnsafePointer<Pointee>, count: Int) {}
  public func moveInitialize(from source: UnsafeMutablePointer<Pointee>, count: Int) {}
  public func update(from source: UnsafePointer<Pointee>, count: Int) {}
  public func deinitialize(count: Int) -> UnsafeMutableRawPointer {}
  public func move() -> Pointee {}
  public func successor() -> UnsafeMutablePointer<Pointee> {}
  public func predecessor() -> UnsafeMutablePointer<Pointee> {}
  public subscript(i: Int) -> Pointee { get }
}
public struct UnsafeRawPointer: Hashable, Strideable { public init<T>(_ other: UnsafePointer<T>); public func load<T>(fromByteOffset offset: Int = 0, as type: T.Type) -> T {}; public func loadUnaligned<T>(fromByteOffset offset: Int = 0, as type: T.Type) -> T {}; public func assumingMemoryBound<T>(to: T.Type) -> UnsafePointer<T> {}; public func bindMemory<T>(to type: T.Type, capacity count: Int) -> UnsafePointer<T> {} }
public struct UnsafeMutableRawPointer: Hashable, Strideable { public init<T>(_ other: UnsafeMutablePointer<T>); public static func allocate(byteCount: Int, alignment: Int) -> UnsafeMutableRawPointer {}; public func deallocate() {}; public func load<T>(fromByteOffset offset: Int = 0, as type: T.Type) -> T {}; public func storeBytes<T>(of value: T, toByteOffset offset: Int = 0, as type: T.Type) {}; public func copyMemory(from source: UnsafeRawPointer, byteCount: Int) {}; public func assumingMemoryBound<T>(to: T.Type) -> UnsafeMutablePointer<T> {}; public func bindMemory<T>(to type: T.Type, capacity count: Int) -> UnsafeMutablePointer<T> {} }
public struct UnsafeBufferPointer<Element>: RandomAccessCollection {
  public typealias Index = Int
  public typealias Indices = Range<Int>
  public typealias SubSequence = Slice<UnsafeBufferPointer<Element>>
  public typealias Iterator = IndexingIterator<UnsafeBufferPointer<Element>>
  public init(start: UnsafePointer<Element>?, count: Int)
  public init(_ other: UnsafeMutableBufferPointer<Element>)
  public init(rebasing slice: Slice<UnsafeBufferPointer<Element>>)
  public var baseAddress: UnsafePointer<Element>? { get }
  public func extracting(_ bounds: Range<Int>) -> UnsafeBufferPointer<Element> {}
}
public struct UnsafeMutableBufferPointer<Element>: RandomAccessCollection, MutableCollection {
  public typealias Index = Int
  public typealias Indices = Range<Int>
  public typealias SubSequence = Slice<UnsafeMutableBufferPointer<Element>>
  public typealias Iterator = IndexingIterator<UnsafeMutableBufferPointer<Element>>
  public init(start: UnsafeMutablePointer<Element>?, count: Int)
  public init(mutating other: UnsafeBufferPointer<Element>)
  public init(rebasing slice: Slice<UnsafeMutableBufferPointer<Element>>)
  public static func allocate(capacity count: Int) -> UnsafeMutableBufferPointer<Element> {}
  public var baseAddress: UnsafeMutablePointer<Element>? { get }
  public func deallocate() {}
  public func initialize(repeating repeatedValue: Element) {}
  public func initialize<S: Sequence>(from source: S) -> (S.Iterator, Int) {}
  public func initialize<C: Collection>(fromContentsOf source: C) -> Int {}
  public func initializeElement(at index: Int, to value: Element) {}
  public func moveInitialize(fromContentsOf source: UnsafeMutableBufferPointer<Element>) -> Int {}
  public func moveElement(from index: Int) -> Element {}
  public func deinitializeElement(at index: Int) {}
  public func deinitialize() -> UnsafeMutableRawBufferPointer {}
  public func extracting(_ bounds: Range<Int>) -> UnsafeMutableBufferPointer<Element> {}
}
public struct UnsafeRawBufferPointer: RandomAccessCollection { public typealias Element = UInt8; public typealias Index = Int; public typealias SubSequence = Slice<UnsafeRawBufferPointer>; public typealias Iterator = IndexingIterator<UnsafeRawBufferPointer>; public var baseAddress: UnsafeRawPointer? { get }; public init<T>(_ buffer: UnsafeBufferPointer<T>); public func bindMemory<T>(to type: T.Type) -> UnsafeBufferPointer<T> {}; public func load<T>(fromByteOffset offset: Int = 0, as type: T.Type) -> T {} }
public struct UnsafeMutableRawBufferPointer: RandomAccessCollection { public typealias Element = UInt8; public typealias Index = Int; public typealias SubSequence = Slice<UnsafeMutableRawBufferPointer>; public typealias Iterator = IndexingIterator<UnsafeMutableRawBufferPointer>; public var baseAddress: UnsafeMutableRawPointer? { get }; public func bindMemory<T>(to type: T.Type) -> UnsafeMutableBufferPointer<T> {}; public func copyBytes<C: Collection>(from source: C) {} }
public struct Unmanaged<Instance> { public static func passUnretained(_ value: Instance) -> Unmanaged<Instance> {}; public static func passRetained(_ value: Instance) -> Unmanaged<Instance> {}; public func toOpaque() -> UnsafeMutableRawPointer {}; public func takeUnretainedValue() -> Instance {}; public func takeRetainedValue() -> Instance {}; public func release() {} }
public struct Span<Element> {
  public var count: Int { get }
  public var isEmpty: Bool { get }
  public var indices: Range<Int> { get }
  public var bytes: RawSpan { get }
  public init(_unsafeElements buffer: UnsafeBufferPointer<Element>)
  public init(_unsafeStart pointer: UnsafePointer<Element>, count: Int)
  public subscript(position: Int) -> Element { get }
  public func extracting(_ bounds: Range<Int>) -> Span<Element> {}
  public func extracting(first maxLength: Int) -> Span<Element> {}
  public func extracting(last maxLength: Int) -> Span<Element> {}
  public func extracting(droppingFirst k: Int) -> Span<Element> {}
  public func extracting(droppingLast k: Int) -> Span<Element> {}
  public func withUnsafeBufferPointer<R>(_ body: (UnsafeBufferPointer<Element>) throws -> R) -> R {}
  public func isIdentical(to other: Span<Element>) -> Bool {}
}
public struct MutableSpan<Element> {
  public var count: Int { get }
  public var isEmpty: Bool { get }
  public var indices: Range<Int> { get }
  public var span: Span<Element> { get }
  public init(_unsafeElements buffer: UnsafeMutableBufferPointer<Element>)
  public init(_unsafeStart start: UnsafeMutablePointer<Element>, count: Int)
  public subscript(position: Int) -> Element { get }
  public mutating func swapAt(_ i: Int, _ j: Int) {}
  public mutating func update(repeating repeatedValue: Element) {}
  public mutating func extracting(_ bounds: Range<Int>) -> MutableSpan<Element> {}
  public mutating func extracting(first maxLength: Int) -> MutableSpan<Element> {}
  public mutating func extracting(last maxLength: Int) -> MutableSpan<Element> {}
  public mutating func extracting(droppingFirst k: Int) -> MutableSpan<Element> {}
  public mutating func extracting(droppingLast k: Int) -> MutableSpan<Element> {}
  public func withUnsafeBufferPointer<R>(_ body: (UnsafeBufferPointer<Element>) throws -> R) -> R {}
  public mutating func withUnsafeMutableBufferPointer<R>(_ body: (UnsafeMutableBufferPointer<Element>) throws -> R) -> R {}
}
public struct OutputSpan<Element> {
  public let capacity: Int
  public var count: Int { get }
  public var freeCapacity: Int { get }
  public var isEmpty: Bool { get }
  public var isFull: Bool { get }
  public var span: Span<Element> { get }
  public var mutableSpan: MutableSpan<Element> { get }
  public init()
  public init(buffer: UnsafeMutableBufferPointer<Element>, initializedCount: Int)
  public mutating func append(_ value: Element) {}
  public mutating func append(repeating repeatedValue: Element, count: Int) {}
  public mutating func removeLast() -> Element {}
  public mutating func removeLast(_ k: Int) {}
  public mutating func removeAll() {}
  public func finalize(for buffer: UnsafeMutableBufferPointer<Element>) -> Int {}
  public mutating func withUnsafeMutableBufferPointer<R>(_ body: (UnsafeMutableBufferPointer<Element>, inout Int) throws -> R) -> R {}
}
public struct RawSpan { public var byteCount: Int { get }; public var isEmpty: Bool { get }; public init(_unsafeBytes buffer: UnsafeRawBufferPointer); public func extracting(_ bounds: Range<Int>) -> RawSpan {} }
public struct UTF8Span { public var count: Int { get }; public var isEmpty: Bool { get }; public var isASCII: Bool { get }; public var span: Span<UInt8> { get } }
open class ManagedBuffer<Header, Element> { public final class func create(minimumCapacity: Int, makingHeaderWith factory: (ManagedBuffer<Header, Element>) throws -> Header) -> ManagedBuffer<Header, Element> {}; public var header: Header { get }; public var capacity: Int { get }; public func withUnsafeMutablePointers<R>(_ body: (UnsafeMutablePointer<Header>, UnsafeMutablePointer<Element>) throws -> R) -> R {}; public func withUnsafeMutablePointerToElements<R>(_ body: (UnsafeMutablePointer<Element>) throws -> R) -> R {}; public func withUnsafeMutablePointerToHeader<R>(_ body: (UnsafeMutablePointer<Header>) throws -> R) -> R {} }
public enum MemoryLayout<T> {
  public static var size: Int { get }
  public static var stride: Int { get }
  public static var alignment: Int { get }
  public static func size(ofValue value: T) -> Int {}
  public static func stride(ofValue value: T) -> Int {}
}

// -- Coding ----------------------------------------------------------------------------

public protocol Encoder { var codingPath: [any CodingKey] { get }; var userInfo: [CodingUserInfoKey: Any] { get }; func container<Key: CodingKey>(keyedBy type: Key.Type) -> KeyedEncodingContainer<Key>; func unkeyedContainer() -> any UnkeyedEncodingContainer; func singleValueContainer() -> any SingleValueEncodingContainer }
public protocol Decoder { var codingPath: [any CodingKey] { get }; var userInfo: [CodingUserInfoKey: Any] { get }; func container<Key: CodingKey>(keyedBy type: Key.Type) throws -> KeyedDecodingContainer<Key>; func unkeyedContainer() throws -> any UnkeyedDecodingContainer; func singleValueContainer() throws -> any SingleValueDecodingContainer }
public struct KeyedEncodingContainer<Key: CodingKey> { public var codingPath: [any CodingKey] { get }; public mutating func encode<T: Encodable>(_ value: T, forKey key: Key) throws {}; public mutating func encodeIfPresent<T: Encodable>(_ value: T?, forKey key: Key) throws {}; public mutating func encodeNil(forKey key: Key) throws {}; public mutating func superEncoder() -> any Encoder {}; public mutating func superEncoder(forKey key: Key) -> any Encoder {} }
public struct KeyedDecodingContainer<Key: CodingKey> { public var allKeys: [Key] { get }; public func contains(_ key: Key) -> Bool {}; public func decode<T: Decodable>(_ type: T.Type, forKey key: Key) throws -> T {}; public func decodeIfPresent<T: Decodable>(_ type: T.Type, forKey key: Key) throws -> T? {}; public func decodeNil(forKey key: Key) throws -> Bool {}; public func superDecoder() throws -> any Decoder {} }
public protocol UnkeyedEncodingContainer { var count: Int { get }; mutating func encode<T: Encodable>(_ value: T) throws; mutating func encodeNil() throws; mutating func superEncoder() -> any Encoder }
public protocol UnkeyedDecodingContainer { var isAtEnd: Bool { get }; var count: Int? { get }; var currentIndex: Int { get }; mutating func decode<T: Decodable>(_ type: T.Type) throws -> T; mutating func decodeNil() throws -> Bool }
public protocol SingleValueEncodingContainer { mutating func encode<T: Encodable>(_ value: T) throws; mutating func encodeNil() throws }
public protocol SingleValueDecodingContainer { func decode<T: Decodable>(_ type: T.Type) throws -> T; func decodeNil() -> Bool }

// -- Concurrency -----------------------------------------------------------------------

public struct Task<Success, Failure> {
  public init(name: String? = nil, priority: TaskPriority? = nil, operation: @escaping () async throws -> Success)
  public static func detached(priority: TaskPriority? = nil, operation: @escaping () async throws -> Success) -> Task<Success, any Error> {}
  public static func sleep(nanoseconds duration: UInt64) async throws {}
  public static func yield() async {}
  public static func checkCancellation() throws {}
  public static var isCancelled: Bool { get }
  public var isCancelled: Bool { get }
  public var value: Success { get }
  public var result: Result<Success, any Error> { get }
  public func cancel() {}
}
public protocol AsyncIteratorProtocol<Element> { associatedtype Element; mutating func next() async throws -> Element? }
public protocol AsyncSequence<Element> { associatedtype Element; associatedtype AsyncIterator: AsyncIteratorProtocol; func makeAsyncIterator() -> AsyncIterator }
extension AsyncSequence {
  public func map<T>(_ transform: @escaping (Element) async throws -> T) -> AsyncMapSequence<Self, T> {}
  public func filter(_ isIncluded: @escaping (Element) async -> Bool) -> AsyncFilterSequence<Self> {}
  public func compactMap<T>(_ transform: @escaping (Element) async throws -> T?) -> AsyncCompactMapSequence<Self, T> {}
  public func reduce<R>(_ initialResult: R, _ nextPartialResult: (R, Element) async throws -> R) async throws -> R {}
  public func first(where predicate: (Element) async throws -> Bool) async throws -> Element? {}
}
public struct AsyncMapSequence<Base: AsyncSequence, Transformed>: AsyncSequence { public typealias Element = Transformed }
public struct AsyncCompactMapSequence<Base: AsyncSequence, ElementOfResult>: AsyncSequence { public typealias Element = ElementOfResult }
public struct AsyncFilterSequence<Base: AsyncSequence>: AsyncSequence { public typealias Element = Base.Element }
public struct AsyncStream<Element>: AsyncSequence {
  public struct Continuation { public func yield(_ value: Element) {}; public func finish() {}; public func finish(throwing error: (any Error)?) {} }
  public init(_ elementType: Element.Type = Element.self, bufferingPolicy limit: Any = 0, _ build: (AsyncStream<Element>.Continuation) -> Void)
  public static func makeStream(of elementType: Element.Type = Element.self) -> (stream: AsyncStream<Element>, continuation: AsyncStream<Element>.Continuation) {}
}
public struct AsyncThrowingStream<Element, Failure>: AsyncSequence {
  public struct Continuation { public func yield(_ value: Element) {}; public func finish() {}; public func finish(throwing error: (any Error)?) {} }
  public init(_ elementType: Element.Type = Element.self, bufferingPolicy limit: Any = 0, _ build: (AsyncThrowingStream<Element, Failure>.Continuation) -> Void)
}
public struct TaskGroup<ChildTaskResult>: AsyncSequence { public typealias Element = ChildTaskResult; public mutating func addTask(priority: TaskPriority? = nil, operation: @escaping () async throws -> ChildTaskResult) {}; public mutating func next() async throws -> ChildTaskResult? {}; public mutating func waitForAll() async throws {}; public func cancelAll() {} }
public struct CheckedContinuation<T, E> { public func resume(returning value: T) {}; public func resume(throwing error: any Error) {}; public func resume(with result: Result<T, any Error>) {}; public func resume() {} }

// -- Functions -------------------------------------------------------------------------

public func min<T: Comparable>(_ x: T, _ y: T) -> T {}
public func min<T: Comparable>(_ x: T, _ y: T, _ z: T, _ rest: T...) -> T {}
public func max<T: Comparable>(_ x: T, _ y: T) -> T {}
public func max<T: Comparable>(_ x: T, _ y: T, _ z: T, _ rest: T...) -> T {}
public func abs<T: SignedNumeric>(_ x: T) -> T {}
public func numericCast<T: BinaryInteger, U: BinaryInteger>(_ x: T) -> U {}
public func swap<T>(_ a: inout T, _ b: inout T) {}
public func zip<A: Sequence, B: Sequence>(_ sequence1: A, _ sequence2: B) -> Zip2Sequence<A, B> {}
public func stride<T: Strideable>(from start: T, to end: T, by stride: Int) -> StrideTo<T> {}
public func stride<T: Strideable>(from start: T, through end: T, by stride: Int) -> StrideThrough<T> {}
public func repeatElement<T>(_ element: T, count n: Int) -> Repeated<T> {}
public func sequence<T>(first: T, next: @escaping (T) -> T?) -> UnfoldFirstSequence<T> {}
public func sequence<T, State>(state: State, next: @escaping (inout State) -> T?) -> UnfoldSequence<T, State> {}
public func print(_ items: Any..., separator: String = " ", terminator: String = "\n") {}
public func print<Target: TextOutputStream>(_ items: Any..., separator: String = " ", terminator: String = "\n", to output: inout Target) {}
public func debugPrint(_ items: Any..., separator: String = " ", terminator: String = "\n") {}
public func dump<T>(_ value: T) -> T {}
public func readLine(strippingNewline: Bool = true) -> String? {}
public func assert(_ condition: @autoclosure () -> Bool, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func assertionFailure(_ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func precondition(_ condition: @autoclosure () -> Bool, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func preconditionFailure(_ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) -> Never {}
public func fatalError(_ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) -> Never {}
public func withUnsafePointer<T, R>(to value: T, _ body: (UnsafePointer<T>) throws -> R) -> R {}
public func withUnsafeMutablePointer<T, R>(to value: inout T, _ body: (UnsafeMutablePointer<T>) throws -> R) -> R {}
public func withUnsafeBytes<T, R>(of value: T, _ body: (UnsafeRawBufferPointer) throws -> R) -> R {}
public func withUnsafeMutableBytes<T, R>(of value: inout T, _ body: (UnsafeMutableRawBufferPointer) throws -> R) -> R {}
public func withExtendedLifetime<T, R>(_ x: T, _ body: () throws -> R) -> R {}
public func withExtendedLifetime<T, R>(_ x: T, _ body: (T) throws -> R) -> R {}
public func withoutActuallyEscaping<C, R>(_ closure: C, do body: (C) throws -> R) -> R {}
public func unsafeBitCast<T, U>(_ x: T, to type: U.Type) -> U {}
public func unsafeDowncast<T>(_ x: AnyObject, to type: T.Type) -> T {}
public func isKnownUniquelyReferenced<T>(_ object: inout T) -> Bool {}
public func withTaskGroup<C, R>(of childTaskResultType: C.Type, returning returnType: R.Type = R.self, body: (inout TaskGroup<C>) async -> R) async -> R {}
public func withThrowingTaskGroup<C, R>(of childTaskResultType: C.Type, returning returnType: R.Type = R.self, body: (inout TaskGroup<C>) async throws -> R) async throws -> R {}
public func withCheckedContinuation<T>(function: String = "", _ body: (CheckedContinuation<T, Never>) -> Void) async -> T {}
public func withCheckedThrowingContinuation<T>(function: String = "", _ body: (CheckedContinuation<T, any Error>) -> Void) async throws -> T {}
public func withTaskCancellationHandler<T>(operation: () async throws -> T, onCancel handler: () -> Void) async throws -> T {}

// -- Combine ---------------------------------------------------------------------------

public protocol Publisher<Output, Failure> { associatedtype Output; associatedtype Failure }
extension Publisher {
  public func map<T>(_ transform: @escaping (Output) -> T) -> Publishers.Map<Self, T> {}
  public func tryMap<T>(_ transform: @escaping (Output) throws -> T) -> Publishers.TryMap<Self, T> {}
  public func compactMap<T>(_ transform: @escaping (Output) -> T?) -> Publishers.CompactMap<Self, T> {}
  public func flatMap<P: Publisher>(maxPublishers: Subscribers.Demand = .unlimited, _ transform: @escaping (Output) -> P) -> Publishers.FlatMap<P, Self> {}
  public func flatMap<P: Publisher>(maxPublishers: Subscribers.Demand = .unlimited, _ transform: @escaping (Output) -> P) -> Publishers.FlatMap<P, Publishers.SetFailureType<Self, P.Failure>> where Failure == Never {}
  public func switchToLatest() -> Publishers.SwitchToLatest<Output, Self> {}
  public func switchToLatest() -> Publishers.SwitchToLatest<Output, Publishers.SetFailureType<Self, Output.Failure>> where Failure == Never {}
  public func filter(_ isIncluded: @escaping (Output) -> Bool) -> Publishers.Filter<Self> {}
  public func removeDuplicates() -> Publishers.RemoveDuplicates<Self> {}
  public func removeDuplicates(by predicate: @escaping (Output, Output) -> Bool) -> Publishers.RemoveDuplicates<Self> {}
  public func first() -> Publishers.First<Self> {}
  public func first(where predicate: @escaping (Output) -> Bool) -> Publishers.FirstWhere<Self> {}
  public func dropFirst(_ count: Int = 1) -> Publishers.Drop<Self> {}
  public func scan<T>(_ initialResult: T, _ nextPartialResult: @escaping (T, Output) -> T) -> Publishers.Scan<Self, T> {}
  public func collect() -> Publishers.Collect<Self> {}
  public func share() -> Publishers.Share<Self> {}
  public func handleEvents(receiveSubscription: ((any Subscription) -> Void)? = nil, receiveOutput: ((Output) -> Void)? = nil, receiveCompletion: ((Subscribers.Completion<Failure>) -> Void)? = nil, receiveCancel: (() -> Void)? = nil, receiveRequest: ((Subscribers.Demand) -> Void)? = nil) -> Publishers.HandleEvents<Self> {}
  public func receive<S>(on scheduler: S, options: S.SchedulerOptions? = nil) -> Publishers.ReceiveOn<Self, S> {}
  public func subscribe<S>(on scheduler: S, options: S.SchedulerOptions? = nil) -> Publishers.SubscribeOn<Self, S> {}
  public func debounce<S>(for dueTime: S.SchedulerTimeType.Stride, scheduler: S, options: S.SchedulerOptions? = nil) -> Publishers.Debounce<Self, S> {}
  public func throttle<S>(for interval: S.SchedulerTimeType.Stride, scheduler: S, latest: Bool) -> Publishers.Throttle<Self, S> {}
  public func delay<S>(for interval: S.SchedulerTimeType.Stride, tolerance: S.SchedulerTimeType.Stride? = nil, scheduler: S, options: S.SchedulerOptions? = nil) -> Publishers.Delay<Self, S> {}
  public func merge(with other: Self) -> Publishers.MergeMany<Self> {}
  public func merge<P: Publisher>(with other: P) -> Publishers.Merge<Self, P> {}
  public func combineLatest<P: Publisher>(_ other: P) -> Publishers.CombineLatest<Self, P> {}
  public func combineLatest<P: Publisher, T>(_ other: P, _ transform: @escaping (Output, P.Output) -> T) -> Publishers.Map<Publishers.CombineLatest<Self, P>, T> {}
  public func combineLatest<P: Publisher, Q: Publisher>(_ publisher1: P, _ publisher2: Q) -> Publishers.CombineLatest3<Self, P, Q> {}
  public func zip<P: Publisher>(_ other: P) -> Publishers.Zip<Self, P> {}
  public func zip<P: Publisher, T>(_ other: P, _ transform: @escaping (Output, P.Output) -> T) -> Publishers.Map<Publishers.Zip<Self, P>, T> {}
  public func zip<P: Publisher, Q: Publisher>(_ publisher1: P, _ publisher2: Q) -> Publishers.Zip3<Self, P, Q> {}
  public func mapError<E>(_ transform: @escaping (Failure) -> E) -> Publishers.MapError<Self, E> {}
  public func setFailureType<E>(to failureType: E.Type) -> Publishers.SetFailureType<Self, E> {}
  public func replaceError(with output: Output) -> Publishers.ReplaceError<Self> {}
  public func `catch`<P: Publisher>(_ handler: @escaping (Failure) -> P) -> Publishers.Catch<Self, P> {}
  public func eraseToAnyPublisher() -> AnyPublisher<Output, Failure> {}
  public func sink(receiveCompletion: @escaping (Subscribers.Completion<Failure>) -> Void, receiveValue: @escaping (Output) -> Void) -> AnyCancellable {}
  public func sink(receiveValue: @escaping (Output) -> Void) -> AnyCancellable {}
  public func assign<Root>(to keyPath: ReferenceWritableKeyPath<Root, Output>, on object: Root) -> AnyCancellable {}
}
public enum Publishers {
  public struct Map<Upstream: Publisher, Output>: Publisher { public typealias Failure = Upstream.Failure }
  public struct TryMap<Upstream: Publisher, Output>: Publisher { public typealias Failure = any Error }
  public struct CompactMap<Upstream: Publisher, Output>: Publisher { public typealias Failure = Upstream.Failure }
  public struct FlatMap<NewPublisher: Publisher, Upstream: Publisher>: Publisher { public typealias Output = NewPublisher.Output; public typealias Failure = Upstream.Failure }
  public struct SwitchToLatest<P: Publisher, Upstream: Publisher>: Publisher { public typealias Output = P.Output; public typealias Failure = Upstream.Failure }
  public struct Filter<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct RemoveDuplicates<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct First<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct FirstWhere<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct Drop<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct HandleEvents<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public final class Share<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct ReceiveOn<Upstream: Publisher, Context>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct SubscribeOn<Upstream: Publisher, Context>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct Debounce<Upstream: Publisher, Context>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct Throttle<Upstream: Publisher, Context>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct Delay<Upstream: Publisher, Context>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct Scan<Upstream: Publisher, Output>: Publisher { public typealias Failure = Upstream.Failure }
  public struct Collect<Upstream: Publisher>: Publisher { public typealias Output = [Upstream.Output]; public typealias Failure = Upstream.Failure }
  public struct MapError<Upstream: Publisher, Failure>: Publisher { public typealias Output = Upstream.Output; }
  public struct SetFailureType<Upstream: Publisher, Failure>: Publisher { public typealias Output = Upstream.Output; }
  public struct ReplaceError<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Never }
  public struct Catch<Upstream: Publisher, NewPublisher: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = NewPublisher.Failure }
  public struct Merge<A: Publisher, B: Publisher>: Publisher { public typealias Output = A.Output; public typealias Failure = A.Failure }
  public struct MergeMany<Upstream: Publisher>: Publisher { public typealias Output = Upstream.Output; public typealias Failure = Upstream.Failure }
  public struct Merge3<A: Publisher, B: Publisher, C: Publisher>: Publisher { public typealias Output = A.Output; public typealias Failure = A.Failure }
  public struct Merge4<A: Publisher, B: Publisher, C: Publisher, D: Publisher>: Publisher { public typealias Output = A.Output; public typealias Failure = A.Failure }
  public struct Merge5<A: Publisher, B: Publisher, C: Publisher, D: Publisher, E: Publisher>: Publisher { public typealias Output = A.Output; public typealias Failure = A.Failure }
  public struct Merge6<A: Publisher, B: Publisher, C: Publisher, D: Publisher, E: Publisher, F: Publisher>: Publisher { public typealias Output = A.Output; public typealias Failure = A.Failure }
  public struct Merge7<A: Publisher, B: Publisher, C: Publisher, D: Publisher, E: Publisher, F: Publisher, G: Publisher>: Publisher { public typealias Output = A.Output; public typealias Failure = A.Failure }
  public struct Merge8<A: Publisher, B: Publisher, C: Publisher, D: Publisher, E: Publisher, F: Publisher, G: Publisher, H: Publisher>: Publisher { public typealias Output = A.Output; public typealias Failure = A.Failure }
  public struct CombineLatest<A: Publisher, B: Publisher>: Publisher { public typealias Output = (A.Output, B.Output); public typealias Failure = A.Failure }
  public struct CombineLatest3<A: Publisher, B: Publisher, C: Publisher>: Publisher { public typealias Output = (A.Output, B.Output, C.Output); public typealias Failure = A.Failure }
  public struct Zip<A: Publisher, B: Publisher>: Publisher { public typealias Output = (A.Output, B.Output); public typealias Failure = A.Failure }
  public struct Zip3<A: Publisher, B: Publisher, C: Publisher>: Publisher { public typealias Output = (A.Output, B.Output, C.Output); public typealias Failure = A.Failure }
}
// The operators that join with the one before.
extension Publishers.Map {
  public func map<T>(_ transform: @escaping (Output) -> T) -> Publishers.Map<Upstream, T> {}
  public func tryMap<T>(_ transform: @escaping (Output) throws -> T) -> Publishers.TryMap<Upstream, T> {}
}
extension Publishers.TryMap {
  public func map<T>(_ transform: @escaping (Output) -> T) -> Publishers.TryMap<Upstream, T> {}
  public func tryMap<T>(_ transform: @escaping (Output) throws -> T) -> Publishers.TryMap<Upstream, T> {}
}
extension Publishers.CompactMap {
  public func map<T>(_ transform: @escaping (Output) -> T) -> Publishers.CompactMap<Upstream, T> {}
  public func compactMap<T>(_ transform: @escaping (Output) -> T?) -> Publishers.CompactMap<Upstream, T> {}
}
extension Publishers.Filter { public func filter(_ isIncluded: @escaping (Output) -> Bool) -> Publishers.Filter<Upstream> {} }
extension Publishers.SetFailureType { public func setFailureType<E>(to failure: E.Type) -> Publishers.SetFailureType<Upstream, E> {} }
extension Publishers.MergeMany { public func merge(with other: Upstream) -> Publishers.MergeMany<Upstream> {} }
extension Publishers.Merge { public func merge<P: Publisher>(with other: P) -> Publishers.Merge3<A, B, P> {} }
extension Publishers.Merge3 { public func merge<P: Publisher>(with other: P) -> Publishers.Merge4<A, B, C, P> {} }
extension Publishers.Merge4 { public func merge<P: Publisher>(with other: P) -> Publishers.Merge5<A, B, C, D, P> {} }
extension Publishers.Merge5 { public func merge<P: Publisher>(with other: P) -> Publishers.Merge6<A, B, C, D, E, P> {} }
extension Publishers.Merge6 { public func merge<P: Publisher>(with other: P) -> Publishers.Merge7<A, B, C, D, E, F, P> {} }
extension Publishers.Merge7 { public func merge<P: Publisher>(with other: P) -> Publishers.Merge8<A, B, C, D, E, F, G, P> {} }
public enum Subscribers { public enum Completion<Failure> { case finished; case failure(Failure) } }
public struct AnyPublisher<Output, Failure>: CustomStringConvertible, Publisher { public init<P: Publisher>(_ publisher: P) where P.Output == Output, P.Failure == Failure }
public final class PassthroughSubject<Output, Failure>: Publisher, Subject { public init(); public func send(_ input: Output) {}; public func send() {}; public func send(completion: Subscribers.Completion<Failure>) {} }
public final class CurrentValueSubject<Output, Failure>: Publisher, Subject { public init(_ value: Output); public var value: Output { get }; public func send(_ input: Output) {}; public func send() {}; public func send(completion: Subscribers.Completion<Failure>) {} }
public final class AnyCancellable: Cancellable, Hashable { public init(_ cancel: @escaping () -> Void); public func cancel() {}; public func store<C: RangeReplaceableCollection>(in collection: inout C) {}; public func store(in set: inout Set<AnyCancellable>) {} }

// -- XCTest ----------------------------------------------------------------------------

public struct XCTestError: Error { public init(_ code: Any) {} }
public struct XCTSkip: Error { public init(_ message: @autoclosure () -> String? = nil, file: StaticString = "", line: UInt = 0) {} }
public func XCTAssert(_ expression: @autoclosure () throws -> Bool, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertTrue(_ expression: @autoclosure () throws -> Bool, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertFalse(_ expression: @autoclosure () throws -> Bool, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertNil(_ expression: @autoclosure () throws -> Any?, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertNotNil(_ expression: @autoclosure () throws -> Any?, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTUnwrap<T>(_ expression: @autoclosure () throws -> T?, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) throws -> T {}
public func XCTAssertEqual<T: Equatable>(_ expression1: @autoclosure () throws -> T, _ expression2: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertEqual<T: FloatingPoint>(_ expression1: @autoclosure () throws -> T, _ expression2: @autoclosure () throws -> T, accuracy: T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertNotEqual<T: Equatable>(_ expression1: @autoclosure () throws -> T, _ expression2: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertIdentical(_ expression1: @autoclosure () throws -> AnyObject?, _ expression2: @autoclosure () throws -> AnyObject?, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertNotIdentical(_ expression1: @autoclosure () throws -> AnyObject?, _ expression2: @autoclosure () throws -> AnyObject?, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertGreaterThan<T: Comparable>(_ expression1: @autoclosure () throws -> T, _ expression2: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertGreaterThanOrEqual<T: Comparable>(_ expression1: @autoclosure () throws -> T, _ expression2: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertLessThan<T: Comparable>(_ expression1: @autoclosure () throws -> T, _ expression2: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertLessThanOrEqual<T: Comparable>(_ expression1: @autoclosure () throws -> T, _ expression2: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTAssertThrowsError<T>(_ expression: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0, _ errorHandler: (any Error) -> Void = { _ in }) {}
public func XCTAssertNoThrow<T>(_ expression: @autoclosure () throws -> T, _ message: @autoclosure () -> String = "", file: StaticString = "", line: UInt = 0) {}
public func XCTFail(_ message: String = "", file: StaticString = "", line: UInt = 0) {}
