// The part of Rust's standard library that calls are typed through.
//
// A signature says what a call takes and gives, nothing more: lifetimes, `Send` and most
// bounds are left out, and an iterator adaptor gives an `impl Iterator`. What is `pub`
// here at the top is in scope in every file. The rest is found by its last name, so a
// module is written only where two items share one (`fmt::Result`, `io::Error`).

// -- Traits every type may have. `derive` and blanket impls are not told apart. --------

pub trait Clone { fn clone(&self) -> Self; fn clone_from(&mut self, source: &Self); }
impl<T> Clone for T {}
pub trait ToOwned { type Owned; fn to_owned(&self) -> Self::Owned; }
impl<T> ToOwned for T { type Owned = T; }
impl ToOwned for str { type Owned = String; }
impl<T> ToOwned for [T] { type Owned = Vec<T>; }
impl ToOwned for Path { type Owned = PathBuf; }
impl ToOwned for OsStr { type Owned = OsString; }
pub trait Default { fn default() -> Self; }
impl<T> Default for T {}
pub trait From<T> { fn from(value: T) -> Self; }
impl<T, U> From<U> for T {}
pub trait Into<T> { fn into(self) -> T; }
impl<T, U> Into<U> for T {}
pub trait TryFrom<T> { type Error; fn try_from(value: T) -> Result<Self, Self::Error>; }
pub trait TryInto<T> { type Error; fn try_into(self) -> Result<T, Self::Error>; }
impl<T, U> TryInto<U> for T {}
pub trait AsRef<T> { fn as_ref(&self) -> &T; }
pub trait AsMut<T> { fn as_mut(&mut self) -> &mut T; }
impl<T, U> AsRef<U> for T {}
impl<T, U> AsMut<U> for T {}
impl<T> AsRef<T> for Box<T> {}
impl<T> AsMut<T> for Box<T> {}
impl<T> AsRef<T> for Rc<T> {}
impl<T> AsRef<T> for Arc<T> {}
trait Borrow<T> { fn borrow(&self) -> &T; }
trait BorrowMut<T> { fn borrow_mut(&mut self) -> &mut T; }
impl<T, U> Borrow<U> for T {}
impl<T, U> BorrowMut<U> for T {}
pub trait ToString { fn to_string(&self) -> String; }
impl<T> ToString for T {}
pub trait PartialEq<R> { fn eq(&self, other: &R) -> bool; fn ne(&self, other: &R) -> bool; }
impl<T, R> PartialEq<R> for T {}
pub trait Eq {}
pub trait PartialOrd<R> {
    fn partial_cmp(&self, other: &R) -> Option<Ordering>;
    fn lt(&self, other: &R) -> bool; fn le(&self, other: &R) -> bool;
    fn gt(&self, other: &R) -> bool; fn ge(&self, other: &R) -> bool;
}
impl<T, R> PartialOrd<R> for T {}
pub trait Ord {
    fn cmp(&self, other: &Self) -> Ordering;
    fn max(self, other: Self) -> Self; fn min(self, other: Self) -> Self;
    fn clamp(self, low: Self, high: Self) -> Self;
}
impl<T> Ord for T {}
trait Hash { fn hash<H>(&self, state: &mut H); }
impl<T> Hash for T {}
trait Hasher { fn finish(&self) -> u64; fn write(&mut self, bytes: &[u8]); }
trait BuildHasher { type Hasher; fn build_hasher(&self) -> Self::Hasher; }
pub trait Drop { fn drop(&mut self); }
trait Any { fn type_id(&self) -> TypeId; }
impl dyn Any {
    fn downcast_ref<T>(&self) -> Option<&T>; fn downcast_mut<T>(&mut self) -> Option<&mut T>;
    fn is<T>(&self) -> bool;
}
pub trait Copy {}
pub trait Send {}
pub trait Sync {}
pub trait Sized {}
trait Error {
    fn source(&self) -> Option<&dyn Error>; fn description(&self) -> &str;
    fn cause(&self) -> Option<&dyn Error>;
}
trait FromStr { type Err; fn from_str(text: &str) -> Result<Self, Self::Err>; }

trait Deref { type Target; fn deref(&self) -> &Self::Target; }
trait DerefMut: Deref { fn deref_mut(&mut self) -> &mut Self::Target; }
trait Index<I> { type Output; fn index(&self, index: I) -> &Self::Output; }
trait IndexMut<I>: Index<I> { fn index_mut(&mut self, index: I) -> &mut Self::Output; }
trait Add<R> { type Output; fn add(self, other: R) -> Self::Output; }
trait Sub<R> { type Output; fn sub(self, other: R) -> Self::Output; }
trait Mul<R> { type Output; fn mul(self, other: R) -> Self::Output; }
trait Div<R> { type Output; fn div(self, other: R) -> Self::Output; }
trait Rem<R> { type Output; fn rem(self, other: R) -> Self::Output; }
trait BitAnd<R> { type Output; fn bitand(self, other: R) -> Self::Output; }
trait BitOr<R> { type Output; fn bitor(self, other: R) -> Self::Output; }
trait BitXor<R> { type Output; fn bitxor(self, other: R) -> Self::Output; }
trait Shl<R> { type Output; fn shl(self, other: R) -> Self::Output; }
trait Shr<R> { type Output; fn shr(self, other: R) -> Self::Output; }
trait Not { type Output; fn not(self) -> Self::Output; }
trait Neg { type Output; fn neg(self) -> Self::Output; }
trait AddAssign<R> { fn add_assign(&mut self, other: R); }
trait SubAssign<R> { fn sub_assign(&mut self, other: R); }
impl Add<str> for String { type Output = String; }
trait RangeBounds<T> { fn start_bound(&self) -> Bound<&T>; fn end_bound(&self) -> Bound<&T>; }
enum Bound<T> { Included(T), Excluded(T), Unbounded }

trait Future { type Output; fn poll(self, context: &mut Context) -> Poll<Self::Output>; }
trait IntoFuture { type Output; fn into_future(self) -> impl Future<Output = Self::Output>; }
impl<F: Future> Future for Pin<F> { type Output = F::Output; }
impl<F: Future> Future for Box<F> { type Output = F::Output; }
enum Poll<T> { Ready(T), Pending }
struct Context;
struct Waker;
impl Context { fn waker(&self) -> &Waker; fn from_waker(waker: &Waker) -> Context; }

// -- Option and Result ------------------------------------------------------------------

enum Ordering { Less, Equal, Greater }
impl Ordering {
    fn reverse(self) -> Ordering; fn then(self, other: Ordering) -> Ordering;
    fn then_with(self, f: fn() -> Ordering) -> Ordering;
    fn is_eq(self) -> bool; fn is_ne(self) -> bool; fn is_lt(self) -> bool;
    fn is_gt(self) -> bool; fn is_le(self) -> bool; fn is_ge(self) -> bool;
}
struct Reverse<T>(T);

pub enum Option<T> { None, Some(T) }
pub use Option::None;
pub use Option::Some;
impl<T> Option<T> {
    fn is_some(&self) -> bool; fn is_none(&self) -> bool;
    fn is_some_and(self, f: fn(T) -> bool) -> bool; fn is_none_or(self, f: fn(T) -> bool) -> bool;
    fn as_ref(&self) -> Option<&T>; fn as_mut(&mut self) -> Option<&mut T>;
    fn as_deref(&self) -> Option<&<T as Deref>::Target>;
    fn as_deref_mut(&mut self) -> Option<&mut <T as Deref>::Target>;
    fn expect(self, message: &str) -> T; fn unwrap(self) -> T; fn unwrap_or(self, other: T) -> T;
    fn unwrap_or_else(self, f: fn() -> T) -> T; fn unwrap_or_default(self) -> T;
    fn unwrap_unchecked(self) -> T;
    fn map<U>(self, f: fn(T) -> U) -> Option<U>; fn inspect(self, f: fn(&T)) -> Option<T>;
    fn map_or<U>(self, other: U, f: fn(T) -> U) -> U;
    fn map_or_else<U>(self, other: fn() -> U, f: fn(T) -> U) -> U;
    fn ok_or<E>(self, error: E) -> Result<T, E>; fn ok_or_else<E>(self, f: fn() -> E) -> Result<T, E>;
    fn iter(&self) -> impl Iterator<Item = &T>; fn iter_mut(&mut self) -> impl Iterator<Item = &mut T>;
    fn into_iter(self) -> impl Iterator<Item = T>;
    fn and<U>(self, other: Option<U>) -> Option<U>;
    fn and_then<U>(self, f: fn(T) -> Option<U>) -> Option<U>;
    fn filter(self, f: fn(&T) -> bool) -> Option<T>;
    fn or(self, other: Option<T>) -> Option<T>; fn or_else(self, f: fn() -> Option<T>) -> Option<T>;
    fn xor(self, other: Option<T>) -> Option<T>; fn insert(&mut self, value: T) -> &mut T;
    fn get_or_insert(&mut self, value: T) -> &mut T;
    fn get_or_insert_with(&mut self, f: fn() -> T) -> &mut T;
    fn take(&mut self) -> Option<T>; fn take_if(&mut self, f: fn(&mut T) -> bool) -> Option<T>;
    fn replace(&mut self, value: T) -> Option<T>;
    fn zip<U>(self, other: Option<U>) -> Option<(T, U)>;
    fn copied(self) -> Option<T>; fn cloned(self) -> Option<T>;
}
impl<T, E> Option<Result<T, E>> { fn transpose(self) -> Result<Option<T>, E>; }
impl<T> Option<Option<T>> { fn flatten(self) -> Option<T>; }
impl<A, B> Option<(A, B)> { fn unzip(self) -> (Option<A>, Option<B>); }
impl<T> IntoIterator for Option<T> { type Item = T; }

pub enum Result<T, E> { Ok(T), Err(E) }
pub use Result::Ok;
pub use Result::Err;
impl<T, E> Result<T, E> {
    fn is_ok(&self) -> bool; fn is_err(&self) -> bool;
    fn is_ok_and(self, f: fn(T) -> bool) -> bool; fn is_err_and(self, f: fn(E) -> bool) -> bool;
    fn ok(self) -> Option<T>; fn err(self) -> Option<E>;
    fn as_ref(&self) -> Result<&T, &E>; fn as_mut(&mut self) -> Result<&mut T, &mut E>;
    fn as_deref(&self) -> Result<&<T as Deref>::Target, &E>;
    fn map<U>(self, f: fn(T) -> U) -> Result<U, E>; fn map_or<U>(self, other: U, f: fn(T) -> U) -> U;
    fn map_or_else<U>(self, other: fn(E) -> U, f: fn(T) -> U) -> U;
    fn map_err<F>(self, f: fn(E) -> F) -> Result<T, F>;
    fn inspect(self, f: fn(&T)) -> Result<T, E>; fn inspect_err(self, f: fn(&E)) -> Result<T, E>;
    fn iter(&self) -> impl Iterator<Item = &T>; fn into_iter(self) -> impl Iterator<Item = T>;
    fn expect(self, message: &str) -> T; fn unwrap(self) -> T; fn unwrap_or_default(self) -> T;
    fn expect_err(self, message: &str) -> E; fn unwrap_err(self) -> E;
    fn and<U>(self, other: Result<U, E>) -> Result<U, E>;
    fn and_then<U>(self, f: fn(T) -> Result<U, E>) -> Result<U, E>;
    fn or<F>(self, other: Result<T, F>) -> Result<T, F>;
    fn or_else<F>(self, f: fn(E) -> Result<T, F>) -> Result<T, F>;
    fn unwrap_or(self, other: T) -> T; fn unwrap_or_else(self, f: fn(E) -> T) -> T;
    fn copied(self) -> Result<T, E>; fn cloned(self) -> Result<T, E>;
}
impl<T, E> Result<Option<T>, E> { fn transpose(self) -> Option<Result<T, E>>; }
impl<T, E> IntoIterator for Result<T, E> { type Item = T; }
enum ControlFlow<B, C> { Continue(C), Break(B) }

// -- Iterators --------------------------------------------------------------------------

pub trait Iterator {
    type Item;
    fn next(&mut self) -> Option<Self::Item>;
    fn size_hint(&self) -> (usize, Option<usize>);
    fn len(&self) -> usize; fn count(self) -> usize;
    fn last(self) -> Option<Self::Item>; fn nth(&mut self, n: usize) -> Option<Self::Item>;
    fn next_back(&mut self) -> Option<Self::Item>; fn nth_back(&mut self, n: usize) -> Option<Self::Item>;
    fn step_by(self, n: usize) -> impl Iterator<Item = Self::Item>;
    fn chain<U: IntoIterator<Item = Self::Item>>(self, other: U) -> impl Iterator<Item = Self::Item>;
    fn zip<U: IntoIterator>(self, other: U) -> impl Iterator<Item = (Self::Item, U::Item)>;
    fn map<B>(self, f: fn(Self::Item) -> B) -> impl Iterator<Item = B>;
    fn for_each(self, f: fn(Self::Item));
    fn filter(self, f: fn(&Self::Item) -> bool) -> impl Iterator<Item = Self::Item>;
    fn filter_map<B>(self, f: fn(Self::Item) -> Option<B>) -> impl Iterator<Item = B>;
    fn enumerate(self) -> impl Iterator<Item = (usize, Self::Item)>;
    fn peekable(self) -> Peekable<Self>;
    fn skip_while(self, f: fn(&Self::Item) -> bool) -> impl Iterator<Item = Self::Item>;
    fn take_while(self, f: fn(&Self::Item) -> bool) -> impl Iterator<Item = Self::Item>;
    fn map_while<B>(self, f: fn(Self::Item) -> Option<B>) -> impl Iterator<Item = B>;
    fn skip(self, n: usize) -> impl Iterator<Item = Self::Item>;
    fn take(self, n: usize) -> impl Iterator<Item = Self::Item>;
    fn scan<S, B>(self, state: S, f: fn(&mut S, Self::Item) -> Option<B>) -> impl Iterator<Item = B>;
    fn flat_map<U: IntoIterator>(self, f: fn(Self::Item) -> U) -> impl Iterator<Item = U::Item>;
    fn flatten(self) -> impl Iterator<Item = <Self::Item as IntoIterator>::Item>;
    fn fuse(self) -> impl Iterator<Item = Self::Item>;
    fn inspect(self, f: fn(&Self::Item)) -> impl Iterator<Item = Self::Item>;
    fn by_ref(&mut self) -> &mut Self;
    fn collect<B: FromIterator<Self::Item>>(self) -> B;
    fn partition<B: FromIterator<Self::Item>>(self, f: fn(&Self::Item) -> bool) -> (B, B);
    fn fold<B>(self, first: B, f: fn(B, Self::Item) -> B) -> B;
    fn try_fold<B, R>(&mut self, first: B, f: fn(B, Self::Item) -> R) -> R;
    fn try_for_each<R>(&mut self, f: fn(Self::Item) -> R) -> R;
    fn reduce(self, f: fn(Self::Item, Self::Item) -> Self::Item) -> Option<Self::Item>;
    fn all(&mut self, f: fn(Self::Item) -> bool) -> bool;
    fn any(&mut self, f: fn(Self::Item) -> bool) -> bool;
    fn find(&mut self, f: fn(&Self::Item) -> bool) -> Option<Self::Item>;
    fn rfind(&mut self, f: fn(&Self::Item) -> bool) -> Option<Self::Item>;
    fn find_map<B>(&mut self, f: fn(Self::Item) -> Option<B>) -> Option<B>;
    fn position(&mut self, f: fn(Self::Item) -> bool) -> Option<usize>;
    fn rposition(&mut self, f: fn(Self::Item) -> bool) -> Option<usize>;
    fn max(self) -> Option<Self::Item>; fn min(self) -> Option<Self::Item>;
    fn max_by_key<B>(self, f: fn(&Self::Item) -> B) -> Option<Self::Item>;
    fn min_by_key<B>(self, f: fn(&Self::Item) -> B) -> Option<Self::Item>;
    fn max_by(self, f: fn(&Self::Item, &Self::Item) -> Ordering) -> Option<Self::Item>;
    fn min_by(self, f: fn(&Self::Item, &Self::Item) -> Ordering) -> Option<Self::Item>;
    fn rev(self) -> impl Iterator<Item = Self::Item>;
    fn unzip<A, B>(self) -> (A, B);
    fn copied(self) -> impl Iterator<Item = Self::Item>;
    fn cloned(self) -> impl Iterator<Item = Self::Item>;
    fn cycle(self) -> impl Iterator<Item = Self::Item>;
    fn sum<S>(self) -> S; fn product<S>(self) -> S;
    fn eq<U>(self, other: U) -> bool; fn cmp<U>(self, other: U) -> Ordering;
}
pub trait DoubleEndedIterator: Iterator {}
pub trait ExactSizeIterator: Iterator {}
pub trait IntoIterator { type Item; fn into_iter(self) -> impl Iterator<Item = Self::Item>; }
impl<I: Iterator> IntoIterator for I { type Item = I::Item; }
impl<I: Iterator> Iterator for Box<I> { type Item = I::Item; }
pub trait FromIterator<T> { fn from_iter<I: IntoIterator<Item = T>>(iter: I) -> Self; }
pub trait Extend<T> { fn extend<I: IntoIterator<Item = T>>(&mut self, iter: I); }
struct Peekable<I>;
impl<I: Iterator> Iterator for Peekable<I> { type Item = I::Item; }
impl<I: Iterator> Peekable<I> {
    fn peek(&mut self) -> Option<&I::Item>; fn peek_mut(&mut self) -> Option<&mut I::Item>;
    fn next_if(&mut self, f: fn(&I::Item) -> bool) -> Option<I::Item>;
    fn next_if_eq<R>(&mut self, expected: &R) -> Option<I::Item>;
}
struct Rev<I>; struct Enumerate<I>; struct Skip<I>; struct Take<I>; struct Cloned<I>;
struct Copied<I>; struct Fuse<I>; struct Cycle<I>; struct StepBy<I>; struct Chain<A, B>;
struct Zip<A, B>; struct Filter<I, F>; struct Map<I, F>;
impl<I: Iterator> Iterator for Rev<I> { type Item = I::Item; }
impl<I: Iterator> Iterator for Enumerate<I> { type Item = (usize, I::Item); }
impl<I: Iterator> Iterator for Skip<I> { type Item = I::Item; }
impl<I: Iterator> Iterator for Take<I> { type Item = I::Item; }
impl<I: Iterator> Iterator for Cloned<I> { type Item = I::Item; }
impl<I: Iterator> Iterator for Copied<I> { type Item = I::Item; }
impl<I: Iterator> Iterator for Fuse<I> { type Item = I::Item; }
impl<I: Iterator> Iterator for Cycle<I> { type Item = I::Item; }
impl<I: Iterator> Iterator for StepBy<I> { type Item = I::Item; }
impl<A: Iterator, B> Iterator for Chain<A, B> { type Item = A::Item; }
impl<A: Iterator, B: Iterator> Iterator for Zip<A, B> { type Item = (A::Item, B::Item); }
impl<I: Iterator, F> Iterator for Filter<I, F> { type Item = I::Item; }
fn once<T>(value: T) -> impl Iterator<Item = T>;
fn empty<T>() -> impl Iterator<Item = T>;
fn repeat<T>(value: T) -> impl Iterator<Item = T>;
fn repeat_with<T>(f: fn() -> T) -> impl Iterator<Item = T>;
fn from_fn<T>(f: fn() -> Option<T>) -> impl Iterator<Item = T>;
fn successors<T>(first: Option<T>, f: fn(&T) -> Option<T>) -> impl Iterator<Item = T>;
fn zip<A: IntoIterator, B: IntoIterator>(a: A, b: B) -> impl Iterator<Item = (A::Item, B::Item)>;

struct Range<T> { start: T, end: T }
struct RangeInclusive<T>; struct RangeFrom<T> { start: T } struct RangeTo<T> { end: T }
struct RangeFull;
impl<T> Iterator for Range<T> { type Item = T; }
impl<T> Iterator for RangeInclusive<T> { type Item = T; }
impl<T> Iterator for RangeFrom<T> { type Item = T; }
impl<T> Range<T> { fn contains(&self, value: &T) -> bool; fn is_empty(&self) -> bool; }
impl<T> RangeInclusive<T> {
    fn contains(&self, value: &T) -> bool; fn start(&self) -> &T; fn end(&self) -> &T;
}

// -- Pointers and cells -----------------------------------------------------------------

pub struct Box<T>;
struct Rc<T>; struct Arc<T>; struct Weak<T>; struct Cow<T>; struct Pin<T>; struct ManuallyDrop<T>;
struct NonNull<T>; struct PhantomData<T>;
impl<T> Deref for Box<T> { type Target = T; }
impl<T> Deref for Rc<T> { type Target = T; }
impl<T> Deref for Arc<T> { type Target = T; }
impl<T> Deref for Cow<T> { type Target = T; }
impl<T> Deref for Pin<T> { type Target = T; }
impl<T> Deref for ManuallyDrop<T> { type Target = T; }
impl<T> Box<T> {
    fn new(value: T) -> Box<T>; fn pin(value: T) -> Pin<Box<T>>; fn leak(boxed: Box<T>) -> &mut T;
    fn into_raw(boxed: Box<T>) -> *mut T; fn from_raw(raw: *mut T) -> Box<T>;
}
impl<T> Pin<T> {
    fn new(value: T) -> Pin<T>; fn as_mut(&mut self) -> Pin<T>; fn as_ref(&self) -> Pin<T>;
    fn get_mut(self) -> T; fn new_unchecked(value: T) -> Pin<T>; fn set(&mut self, value: T);
}
impl<T> Rc<T> {
    fn new(value: T) -> Rc<T>; fn downgrade(this: &Rc<T>) -> Weak<T>;
    fn get_mut(this: &mut Rc<T>) -> Option<&mut T>; fn make_mut(this: &mut Rc<T>) -> &mut T;
    fn try_unwrap(this: Rc<T>) -> Result<T, Rc<T>>; fn ptr_eq(this: &Rc<T>, other: &Rc<T>) -> bool;
    fn strong_count(this: &Rc<T>) -> usize; fn into_inner(this: Rc<T>) -> Option<T>;
    fn clone(this: &Rc<T>) -> Rc<T>; fn new_cyclic(f: fn(&Weak<T>) -> T) -> Rc<T>;
}
impl<T> Arc<T> {
    fn new(value: T) -> Arc<T>; fn downgrade(this: &Arc<T>) -> Weak<T>;
    fn get_mut(this: &mut Arc<T>) -> Option<&mut T>; fn make_mut(this: &mut Arc<T>) -> &mut T;
    fn try_unwrap(this: Arc<T>) -> Result<T, Arc<T>>; fn ptr_eq(this: &Arc<T>, other: &Arc<T>) -> bool;
    fn strong_count(this: &Arc<T>) -> usize; fn into_inner(this: Arc<T>) -> Option<T>;
    fn clone(this: &Arc<T>) -> Arc<T>; fn new_cyclic(f: fn(&Weak<T>) -> T) -> Arc<T>;
}
impl<T> Weak<T> { fn new() -> Weak<T>; fn upgrade(&self) -> Option<Rc<T>>; }
enum CowKind { Borrowed, Owned }
impl<T: ToOwned> Cow<T> {
    fn into_owned(self) -> T::Owned; fn to_mut(&mut self) -> &mut T::Owned;
    fn Borrowed(value: &T) -> Cow<T>; fn Owned(value: T::Owned) -> Cow<T>;
}

struct Cell<T>; struct RefCell<T>; struct Ref<T>; struct RefMut<T>; struct Mutex<T>;
struct MutexGuard<T>; struct RwLock<T>; struct RwLockReadGuard<T>; struct RwLockWriteGuard<T>;
struct OnceCell<T>; struct OnceLock<T>; struct LazyCell<T>; struct LazyLock<T>; struct PoisonError<T>;
impl<T> Deref for Ref<T> { type Target = T; }
impl<T> Deref for RefMut<T> { type Target = T; }
impl<T> Deref for MutexGuard<T> { type Target = T; }
impl<T> Deref for RwLockReadGuard<T> { type Target = T; }
impl<T> Deref for RwLockWriteGuard<T> { type Target = T; }
impl<T> Deref for LazyCell<T> { type Target = T; }
impl<T> Deref for LazyLock<T> { type Target = T; }
impl<T> Cell<T> {
    fn new(value: T) -> Cell<T>; fn get(&self) -> T; fn set(&self, value: T); fn take(&self) -> T;
    fn replace(&self, value: T) -> T; fn into_inner(self) -> T; fn update(&self, f: fn(T) -> T);
}
impl<T> RefCell<T> {
    fn new(value: T) -> RefCell<T>; fn borrow(&self) -> Ref<T>; fn borrow_mut(&self) -> RefMut<T>;
    fn try_borrow(&self) -> Result<Ref<T>, BorrowError>; fn into_inner(self) -> T;
    fn try_borrow_mut(&self) -> Result<RefMut<T>, BorrowError>; fn take(&self) -> T;
    fn replace(&self, value: T) -> T; fn get_mut(&mut self) -> &mut T;
}
impl<T> Mutex<T> {
    fn new(value: T) -> Mutex<T>; fn lock(&self) -> Result<MutexGuard<T>, PoisonError<T>>;
    fn try_lock(&self) -> Result<MutexGuard<T>, PoisonError<T>>;
    fn into_inner(self) -> Result<T, PoisonError<T>>; fn get_mut(&mut self) -> Result<&mut T, PoisonError<T>>;
}
impl<T> RwLock<T> {
    fn new(value: T) -> RwLock<T>; fn read(&self) -> Result<RwLockReadGuard<T>, PoisonError<T>>;
    fn write(&self) -> Result<RwLockWriteGuard<T>, PoisonError<T>>;
    fn try_read(&self) -> Result<RwLockReadGuard<T>, PoisonError<T>>;
    fn into_inner(self) -> Result<T, PoisonError<T>>;
}
impl<T> OnceCell<T> {
    fn new() -> OnceCell<T>; fn get(&self) -> Option<&T>; fn get_mut(&mut self) -> Option<&mut T>;
    fn get_or_init(&self, f: fn() -> T) -> &T; fn set(&self, value: T) -> Result<(), T>;
    fn get_or_try_init<E>(&self, f: fn() -> Result<T, E>) -> Result<&T, E>;
    fn into_inner(self) -> Option<T>; fn take(&mut self) -> Option<T>;
}
impl<T> OnceLock<T> {
    fn new() -> OnceLock<T>; fn get(&self) -> Option<&T>; fn get_mut(&mut self) -> Option<&mut T>;
    fn get_or_init(&self, f: fn() -> T) -> &T; fn set(&self, value: T) -> Result<(), T>;
    fn into_inner(self) -> Option<T>; fn take(&mut self) -> Option<T>;
}
impl<T> LazyCell<T> { fn new(f: fn() -> T) -> LazyCell<T>; fn force(this: &LazyCell<T>) -> &T; }
impl<T> LazyLock<T> { fn new(f: fn() -> T) -> LazyLock<T>; fn force(this: &LazyLock<T>) -> &T; }

// -- Collections ------------------------------------------------------------------------

pub struct Vec<T>;
struct VecDeque<T>; struct BinaryHeap<T>; struct HashSet<T>; struct BTreeSet<T>;
struct HashMap<K, V>; struct BTreeMap<K, V>;
impl<T> Deref for Vec<T> { type Target = [T]; }
impl<T> Vec<T> {
    fn new() -> Vec<T>; fn with_capacity(n: usize) -> Vec<T>; fn from<U>(value: U) -> Vec<T>;
    fn push(&mut self, value: T); fn pop(&mut self) -> Option<T>;
    fn insert(&mut self, at: usize, value: T); fn remove(&mut self, at: usize) -> T;
    fn swap_remove(&mut self, at: usize) -> T; fn append(&mut self, other: &mut Vec<T>);
    fn truncate(&mut self, n: usize); fn clear(&mut self); fn reserve(&mut self, n: usize);
    fn drain<R>(&mut self, range: R) -> impl Iterator<Item = T>;
    fn splice<R, I: IntoIterator<Item = T>>(&mut self, range: R, with: I) -> impl Iterator<Item = T>;
    fn retain(&mut self, f: fn(&T) -> bool); fn retain_mut(&mut self, f: fn(&mut T) -> bool);
    fn split_off(&mut self, at: usize) -> Vec<T>; fn extend_from_slice(&mut self, other: &[T]);
    fn as_slice(&self) -> &[T]; fn as_mut_slice(&mut self) -> &mut [T];
    fn dedup(&mut self); fn dedup_by_key<K>(&mut self, f: fn(&mut T) -> K);
    fn into_boxed_slice(self) -> Box<[T]>; fn leak(self) -> &mut [T];
    fn resize(&mut self, n: usize, value: T); fn resize_with(&mut self, n: usize, f: fn() -> T);
    fn capacity(&self) -> usize; fn shrink_to_fit(&mut self);
    fn extend<I: IntoIterator<Item = T>>(&mut self, iter: I);
}
impl<T> [T] {
    fn len(&self) -> usize; fn is_empty(&self) -> bool;
    fn first(&self) -> Option<&T>; fn last(&self) -> Option<&T>;
    fn first_mut(&mut self) -> Option<&mut T>; fn last_mut(&mut self) -> Option<&mut T>;
    fn get(&self, at: usize) -> Option<&T>; fn get_mut(&mut self, at: usize) -> Option<&mut T>;
    fn split_first(&self) -> Option<(&T, &[T])>; fn split_last(&self) -> Option<(&T, &[T])>;
    fn split_at(&self, at: usize) -> (&[T], &[T]);
    fn split_at_mut(&mut self, at: usize) -> (&mut [T], &mut [T]);
    fn iter(&self) -> impl Iterator<Item = &T>; fn iter_mut(&mut self) -> impl Iterator<Item = &mut T>;
    fn into_iter(self) -> impl Iterator<Item = T>;
    fn windows(&self, n: usize) -> impl Iterator<Item = &[T]>;
    fn chunks(&self, n: usize) -> impl Iterator<Item = &[T]>;
    fn chunks_exact(&self, n: usize) -> impl Iterator<Item = &[T]>;
    fn chunks_mut(&mut self, n: usize) -> impl Iterator<Item = &mut [T]>;
    fn split(&self, f: fn(&T) -> bool) -> impl Iterator<Item = &[T]>;
    fn contains(&self, value: &T) -> bool; fn starts_with(&self, other: &[T]) -> bool;
    fn ends_with(&self, other: &[T]) -> bool; fn strip_prefix<P>(&self, prefix: &P) -> Option<&[T]>;
    fn swap(&mut self, a: usize, b: usize); fn reverse(&mut self);
    fn sort(&mut self); fn sort_unstable(&mut self);
    fn sort_by(&mut self, f: fn(&T, &T) -> Ordering);
    fn sort_unstable_by(&mut self, f: fn(&T, &T) -> Ordering);
    fn sort_by_key<K>(&mut self, f: fn(&T) -> K); fn sort_unstable_by_key<K>(&mut self, f: fn(&T) -> K);
    fn sort_by_cached_key<K>(&mut self, f: fn(&T) -> K); fn is_sorted(&self) -> bool;
    fn binary_search(&self, value: &T) -> Result<usize, usize>;
    fn binary_search_by(&self, f: fn(&T) -> Ordering) -> Result<usize, usize>;
    fn binary_search_by_key<B>(&self, key: &B, f: fn(&T) -> B) -> Result<usize, usize>;
    fn partition_point(&self, f: fn(&T) -> bool) -> usize;
    fn to_vec(&self) -> Vec<T>; fn into_vec(self) -> Vec<T>; fn repeat(&self, n: usize) -> Vec<T>;
    fn as_slice(&self) -> &[T]; fn map<U>(self, f: fn(T) -> U) -> [U; 1];
    fn copy_from_slice(&mut self, other: &[T]); fn clone_from_slice(&mut self, other: &[T]);
    fn fill(&mut self, value: T); fn rotate_left(&mut self, n: usize); fn rotate_right(&mut self, n: usize);
    fn to_ascii_lowercase(&self) -> Vec<T>; fn is_ascii(&self) -> bool;
}
impl [String] { fn join<S>(&self, with: S) -> String; fn concat(&self) -> String; }
impl [str] { fn join<S>(&self, with: S) -> String; fn concat(&self) -> String; }
impl<T> [Vec<T>] { fn join<S>(&self, with: S) -> Vec<T>; fn concat(&self) -> Vec<T>; }
impl<T> VecDeque<T> {
    fn new() -> VecDeque<T>; fn with_capacity(n: usize) -> VecDeque<T>; fn from<U>(value: U) -> VecDeque<T>;
    fn push_back(&mut self, value: T); fn push_front(&mut self, value: T);
    fn pop_back(&mut self) -> Option<T>; fn pop_front(&mut self) -> Option<T>;
    fn front(&self) -> Option<&T>; fn back(&self) -> Option<&T>;
    fn front_mut(&mut self) -> Option<&mut T>; fn back_mut(&mut self) -> Option<&mut T>;
    fn iter(&self) -> impl Iterator<Item = &T>; fn iter_mut(&mut self) -> impl Iterator<Item = &mut T>;
    fn get(&self, at: usize) -> Option<&T>; fn get_mut(&mut self, at: usize) -> Option<&mut T>;
    fn drain<R>(&mut self, range: R) -> impl Iterator<Item = T>; fn remove(&mut self, at: usize) -> Option<T>;
    fn len(&self) -> usize; fn is_empty(&self) -> bool; fn clear(&mut self);
    fn extend<I: IntoIterator<Item = T>>(&mut self, iter: I); fn contains(&self, value: &T) -> bool;
    fn retain(&mut self, f: fn(&T) -> bool); fn truncate(&mut self, n: usize);
    fn append(&mut self, other: &mut VecDeque<T>); fn make_contiguous(&mut self) -> &mut [T];
}
impl<T> BinaryHeap<T> {
    fn new() -> BinaryHeap<T>; fn push(&mut self, value: T); fn pop(&mut self) -> Option<T>;
    fn peek(&self) -> Option<&T>; fn into_sorted_vec(self) -> Vec<T>; fn into_vec(self) -> Vec<T>;
    fn len(&self) -> usize; fn is_empty(&self) -> bool; fn iter(&self) -> impl Iterator<Item = &T>;
    fn drain(&mut self) -> impl Iterator<Item = T>; fn clear(&mut self);
}
impl<T> HashSet<T> {
    fn new() -> HashSet<T>; fn with_capacity(n: usize) -> HashSet<T>; fn from<U>(value: U) -> HashSet<T>;
    fn with_hasher<S>(hasher: S) -> HashSet<T>;
    fn insert(&mut self, value: T) -> bool; fn replace(&mut self, value: T) -> Option<T>;
    fn contains<Q>(&self, value: &Q) -> bool; fn get<Q>(&self, value: &Q) -> Option<&T>;
    fn remove<Q>(&mut self, value: &Q) -> bool; fn take<Q>(&mut self, value: &Q) -> Option<T>;
    fn iter(&self) -> impl Iterator<Item = &T>; fn drain(&mut self) -> impl Iterator<Item = T>;
    fn len(&self) -> usize; fn is_empty(&self) -> bool; fn clear(&mut self);
    fn extend<I: IntoIterator<Item = T>>(&mut self, iter: I); fn retain(&mut self, f: fn(&T) -> bool);
    fn union(&self, other: &HashSet<T>) -> impl Iterator<Item = &T>;
    fn intersection(&self, other: &HashSet<T>) -> impl Iterator<Item = &T>;
    fn difference(&self, other: &HashSet<T>) -> impl Iterator<Item = &T>;
    fn symmetric_difference(&self, other: &HashSet<T>) -> impl Iterator<Item = &T>;
    fn is_subset(&self, other: &HashSet<T>) -> bool; fn is_superset(&self, other: &HashSet<T>) -> bool;
    fn is_disjoint(&self, other: &HashSet<T>) -> bool; fn reserve(&mut self, n: usize);
}
impl<T> BTreeSet<T> {
    fn new() -> BTreeSet<T>; fn from<U>(value: U) -> BTreeSet<T>; fn insert(&mut self, value: T) -> bool;
    fn contains<Q>(&self, value: &Q) -> bool; fn get<Q>(&self, value: &Q) -> Option<&T>;
    fn remove<Q>(&mut self, value: &Q) -> bool; fn iter(&self) -> impl Iterator<Item = &T>;
    fn first(&self) -> Option<&T>; fn last(&self) -> Option<&T>;
    fn pop_first(&mut self) -> Option<T>; fn pop_last(&mut self) -> Option<T>;
    fn len(&self) -> usize; fn is_empty(&self) -> bool; fn clear(&mut self);
    fn extend<I: IntoIterator<Item = T>>(&mut self, iter: I); fn retain(&mut self, f: fn(&T) -> bool);
    fn range<R>(&self, range: R) -> impl Iterator<Item = &T>;
    fn union(&self, other: &BTreeSet<T>) -> impl Iterator<Item = &T>;
    fn intersection(&self, other: &BTreeSet<T>) -> impl Iterator<Item = &T>;
    fn difference(&self, other: &BTreeSet<T>) -> impl Iterator<Item = &T>;
}
impl<K, V> HashMap<K, V> {
    fn new() -> HashMap<K, V>; fn with_capacity(n: usize) -> HashMap<K, V>; fn from<U>(value: U) -> HashMap<K, V>;
    fn with_hasher<S>(hasher: S) -> HashMap<K, V>;
    fn insert(&mut self, key: K, value: V) -> Option<V>; fn get<Q>(&self, key: &Q) -> Option<&V>;
    fn get_mut<Q>(&mut self, key: &Q) -> Option<&mut V>;
    fn get_key_value<Q>(&self, key: &Q) -> Option<(&K, &V)>; fn remove<Q>(&mut self, key: &Q) -> Option<V>;
    fn remove_entry<Q>(&mut self, key: &Q) -> Option<(K, V)>; fn contains_key<Q>(&self, key: &Q) -> bool;
    fn entry(&mut self, key: K) -> Entry<K, V>;
    fn keys(&self) -> impl Iterator<Item = &K>; fn into_keys(self) -> impl Iterator<Item = K>;
    fn values(&self) -> impl Iterator<Item = &V>; fn into_values(self) -> impl Iterator<Item = V>;
    fn values_mut(&mut self) -> impl Iterator<Item = &mut V>;
    fn iter(&self) -> impl Iterator<Item = (&K, &V)>;
    fn iter_mut(&mut self) -> impl Iterator<Item = (&K, &mut V)>;
    fn drain(&mut self) -> impl Iterator<Item = (K, V)>; fn retain(&mut self, f: fn(&K, &mut V) -> bool);
    fn extend<I: IntoIterator<Item = (K, V)>>(&mut self, iter: I);
    fn len(&self) -> usize; fn is_empty(&self) -> bool; fn clear(&mut self); fn reserve(&mut self, n: usize);
}
impl<K, V> BTreeMap<K, V> {
    fn new() -> BTreeMap<K, V>; fn from<U>(value: U) -> BTreeMap<K, V>;
    fn insert(&mut self, key: K, value: V) -> Option<V>; fn get<Q>(&self, key: &Q) -> Option<&V>;
    fn get_mut<Q>(&mut self, key: &Q) -> Option<&mut V>; fn remove<Q>(&mut self, key: &Q) -> Option<V>;
    fn get_key_value<Q>(&self, key: &Q) -> Option<(&K, &V)>; fn contains_key<Q>(&self, key: &Q) -> bool;
    fn entry(&mut self, key: K) -> Entry<K, V>;
    fn first_key_value(&self) -> Option<(&K, &V)>; fn last_key_value(&self) -> Option<(&K, &V)>;
    fn pop_first(&mut self) -> Option<(K, V)>; fn pop_last(&mut self) -> Option<(K, V)>;
    fn keys(&self) -> impl Iterator<Item = &K>; fn into_keys(self) -> impl Iterator<Item = K>;
    fn values(&self) -> impl Iterator<Item = &V>; fn into_values(self) -> impl Iterator<Item = V>;
    fn values_mut(&mut self) -> impl Iterator<Item = &mut V>;
    fn iter(&self) -> impl Iterator<Item = (&K, &V)>;
    fn iter_mut(&mut self) -> impl Iterator<Item = (&K, &mut V)>;
    fn range<R>(&self, range: R) -> impl Iterator<Item = (&K, &V)>;
    fn range_mut<R>(&mut self, range: R) -> impl Iterator<Item = (&K, &mut V)>;
    fn retain(&mut self, f: fn(&K, &mut V) -> bool); fn extend<I: IntoIterator<Item = (K, V)>>(&mut self, iter: I);
    fn len(&self) -> usize; fn is_empty(&self) -> bool; fn clear(&mut self);
}
enum Entry<K, V> { Occupied(OccupiedEntry<K, V>), Vacant(VacantEntry<K, V>) }
struct OccupiedEntry<K, V>; struct VacantEntry<K, V>;
impl<K, V> Entry<K, V> {
    fn or_insert(self, value: V) -> &mut V; fn or_insert_with(self, f: fn() -> V) -> &mut V;
    fn or_insert_with_key(self, f: fn(&K) -> V) -> &mut V; fn or_default(self) -> &mut V;
    fn and_modify(self, f: fn(&mut V)) -> Entry<K, V>; fn key(&self) -> &K;
}
impl<K, V> OccupiedEntry<K, V> {
    fn get(&self) -> &V; fn get_mut(&mut self) -> &mut V; fn into_mut(self) -> &mut V; fn key(&self) -> &K;
    fn insert(&mut self, value: V) -> V; fn remove(self) -> V; fn remove_entry(self) -> (K, V);
}
impl<K, V> VacantEntry<K, V> { fn insert(self, value: V) -> &mut V; fn key(&self) -> &K; fn into_key(self) -> K; }

impl<T> IntoIterator for Vec<T> { type Item = T; }
impl<T> IntoIterator for [T] { type Item = T; }
impl<T> IntoIterator for VecDeque<T> { type Item = T; }
impl<T> IntoIterator for BinaryHeap<T> { type Item = T; }
impl<T> IntoIterator for HashSet<T> { type Item = T; }
impl<T> IntoIterator for BTreeSet<T> { type Item = T; }
impl<K, V> IntoIterator for HashMap<K, V> { type Item = (K, V); }
impl<K, V> IntoIterator for BTreeMap<K, V> { type Item = (K, V); }
impl<T> FromIterator<T> for Vec<T> {}
impl<T> FromIterator<T> for VecDeque<T> {}
impl<T> FromIterator<T> for BinaryHeap<T> {}
impl<T> FromIterator<T> for HashSet<T> {}
impl<T> FromIterator<T> for BTreeSet<T> {}
impl<T> FromIterator<T> for Box<[T]> {}
impl<T> FromIterator<T> for Rc<[T]> {}
impl<T> FromIterator<T> for Arc<[T]> {}
impl<K, V> FromIterator<(K, V)> for HashMap<K, V> {}
impl<K, V> FromIterator<(K, V)> for BTreeMap<K, V> {}
impl<A, E, V: FromIterator<A>> FromIterator<Result<A, E>> for Result<V, E> {}
impl<A, V: FromIterator<A>> FromIterator<Option<A>> for Option<V> {}
impl<T> Index<usize> for Vec<T> { type Output = T; }
impl<T> Index<usize> for VecDeque<T> { type Output = T; }
impl<K, V, Q> Index<Q> for HashMap<K, V> { type Output = V; }
impl<K, V, Q> Index<Q> for BTreeMap<K, V> { type Output = V; }

mod slice {
    pub struct Iter<T>; pub struct IterMut<T>; pub struct Chunks<T>; pub struct Windows<T>;
    impl<T> Iterator for Iter<T> { type Item = T; }
    impl<T> Iterator for IterMut<T> { type Item = T; }
    impl<T> Iterator for Chunks<T> { type Item = [T]; }
    impl<T> Iterator for Windows<T> { type Item = [T]; }
    impl<T> Iter<T> { fn as_slice(&self) -> &[T]; }
    pub fn from_ref<T>(value: &T) -> &[T];
}
mod vec {
    pub struct IntoIter<T>; pub struct Drain<T>;
    impl<T> Iterator for IntoIter<T> { type Item = T; }
    impl<T> Iterator for Drain<T> { type Item = T; }
    pub use super::Vec;
}
mod vec_deque {
    pub struct IntoIter<T>; pub struct Iter<T>;
    impl<T> Iterator for IntoIter<T> { type Item = T; }
    impl<T> Iterator for Iter<T> { type Item = T; }
    pub use super::VecDeque;
}
mod hash_set {
    pub struct IntoIter<T>; pub struct Iter<T>;
    impl<T> Iterator for IntoIter<T> { type Item = T; }
    impl<T> Iterator for Iter<T> { type Item = T; }
    pub use super::HashSet;
}
mod btree_set {
    pub struct IntoIter<T>; pub struct Iter<T>;
    impl<T> Iterator for IntoIter<T> { type Item = T; }
    impl<T> Iterator for Iter<T> { type Item = T; }
    pub use super::BTreeSet;
}
mod hash_map {
    pub struct Iter<K, V>; pub struct IterMut<K, V>; pub struct IntoIter<K, V>;
    pub struct Keys<K, V>; pub struct Values<K, V>; pub struct ValuesMut<K, V>;
    impl<K, V> Iterator for Iter<K, V> { type Item = (K, V); }
    impl<K, V> Iterator for IterMut<K, V> { type Item = (K, V); }
    impl<K, V> Iterator for IntoIter<K, V> { type Item = (K, V); }
    impl<K, V> Iterator for Keys<K, V> { type Item = K; }
    impl<K, V> Iterator for Values<K, V> { type Item = V; }
    impl<K, V> Iterator for ValuesMut<K, V> { type Item = V; }
    pub use super::HashMap; pub use super::Entry; pub use super::OccupiedEntry; pub use super::VacantEntry;
}
mod btree_map {
    pub use super::hash_map::Iter; pub use super::hash_map::IterMut; pub use super::hash_map::IntoIter;
    pub use super::hash_map::Keys; pub use super::hash_map::Values; pub use super::hash_map::ValuesMut;
    pub use super::BTreeMap; pub use super::Entry; pub use super::OccupiedEntry; pub use super::VacantEntry;
}

// -- Text -------------------------------------------------------------------------------

pub struct String;
struct Utf8Error; struct FromUtf8Error; struct ParseIntError; struct ParseFloatError; struct TypeId;
struct BorrowError;
impl Deref for String { type Target = str; }
impl String {
    fn new() -> String; fn with_capacity(n: usize) -> String; fn from<T>(value: T) -> String;
    fn from_utf8(bytes: Vec<u8>) -> Result<String, FromUtf8Error>; fn from_utf8_lossy(bytes: &[u8]) -> Cow<str>;
    fn push(&mut self, c: char); fn push_str(&mut self, text: &str); fn pop(&mut self) -> Option<char>;
    fn as_str(&self) -> &str; fn as_mut_str(&mut self) -> &mut str; fn into_bytes(self) -> Vec<u8>;
    fn into_boxed_str(self) -> Box<str>; fn clear(&mut self); fn truncate(&mut self, n: usize);
    fn insert(&mut self, at: usize, c: char); fn insert_str(&mut self, at: usize, text: &str);
    fn remove(&mut self, at: usize) -> char; fn retain(&mut self, f: fn(char) -> bool);
    fn drain<R>(&mut self, range: R) -> impl Iterator<Item = char>; fn capacity(&self) -> usize;
    fn replace_range<R>(&mut self, range: R, with: &str); fn split_off(&mut self, at: usize) -> String;
    fn extend<I: IntoIterator>(&mut self, iter: I); fn reserve(&mut self, n: usize);
}
impl str {
    fn len(&self) -> usize; fn is_empty(&self) -> bool; fn as_str(&self) -> &str;
    fn chars(&self) -> Chars; fn char_indices(&self) -> CharIndices; fn bytes(&self) -> impl Iterator<Item = u8>;
    fn as_bytes(&self) -> &[u8]; fn lines(&self) -> Lines; fn split_whitespace(&self) -> impl Iterator<Item = &str>;
    fn split_ascii_whitespace(&self) -> impl Iterator<Item = &str>;
    fn split<P>(&self, by: P) -> impl Iterator<Item = &str>; fn rsplit<P>(&self, by: P) -> impl Iterator<Item = &str>;
    fn splitn<P>(&self, n: usize, by: P) -> impl Iterator<Item = &str>;
    fn rsplitn<P>(&self, n: usize, by: P) -> impl Iterator<Item = &str>;
    fn split_terminator<P>(&self, by: P) -> impl Iterator<Item = &str>;
    fn split_inclusive<P>(&self, by: P) -> impl Iterator<Item = &str>;
    fn matches<P>(&self, by: P) -> impl Iterator<Item = &str>;
    fn match_indices<P>(&self, by: P) -> impl Iterator<Item = (usize, &str)>;
    fn split_once<P>(&self, by: P) -> Option<(&str, &str)>; fn rsplit_once<P>(&self, by: P) -> Option<(&str, &str)>;
    fn split_at(&self, at: usize) -> (&str, &str); fn trim(&self) -> &str; fn trim_start(&self) -> &str;
    fn trim_end(&self) -> &str; fn trim_matches<P>(&self, by: P) -> &str;
    fn trim_start_matches<P>(&self, by: P) -> &str; fn trim_end_matches<P>(&self, by: P) -> &str;
    fn strip_prefix<P>(&self, by: P) -> Option<&str>; fn strip_suffix<P>(&self, by: P) -> Option<&str>;
    fn contains<P>(&self, by: P) -> bool; fn starts_with<P>(&self, by: P) -> bool;
    fn ends_with<P>(&self, by: P) -> bool; fn find<P>(&self, by: P) -> Option<usize>;
    fn rfind<P>(&self, by: P) -> Option<usize>; fn get<R>(&self, range: R) -> Option<&str>;
    fn replace<P>(&self, from: P, to: &str) -> String; fn replacen<P>(&self, from: P, to: &str, n: usize) -> String;
    fn repeat(&self, n: usize) -> String; fn to_lowercase(&self) -> String; fn to_uppercase(&self) -> String;
    fn to_ascii_lowercase(&self) -> String; fn to_ascii_uppercase(&self) -> String;
    fn parse<F: FromStr>(&self) -> Result<F, F::Err>; fn eq_ignore_ascii_case(&self, other: &str) -> bool;
    fn is_char_boundary(&self, at: usize) -> bool; fn into_string(self) -> String; fn is_ascii(&self) -> bool;
    fn from_utf8(bytes: &[u8]) -> Result<&str, Utf8Error>; fn escape_debug(&self) -> impl Iterator<Item = char>;
}
fn from_utf8(bytes: &[u8]) -> Result<&str, Utf8Error>;
impl FromIterator<char> for String {}
impl FromIterator<str> for String {}
impl FromIterator<String> for String {}
struct Chars; struct CharIndices; struct Lines; struct Bytes; struct SplitWhitespace;
impl Iterator for Chars { type Item = char; }
impl Chars { fn as_str(&self) -> &str; }
impl Iterator for CharIndices { type Item = (usize, char); }
impl Iterator for Lines { type Item = str; }
impl Iterator for Bytes { type Item = u8; }
impl Iterator for SplitWhitespace { type Item = str; }
impl char {
    fn is_alphabetic(self) -> bool; fn is_alphanumeric(self) -> bool; fn is_whitespace(self) -> bool;
    fn is_numeric(self) -> bool; fn is_uppercase(self) -> bool; fn is_lowercase(self) -> bool;
    fn is_control(self) -> bool; fn is_digit(self, radix: u32) -> bool; fn is_ascii(&self) -> bool;
    fn is_ascii_digit(&self) -> bool; fn is_ascii_alphabetic(&self) -> bool; fn is_ascii_alphanumeric(&self) -> bool;
    fn is_ascii_punctuation(&self) -> bool; fn is_ascii_whitespace(&self) -> bool; fn is_ascii_uppercase(&self) -> bool;
    fn len_utf8(self) -> usize; fn to_digit(self, radix: u32) -> Option<u32>;
    fn to_ascii_lowercase(&self) -> char; fn to_ascii_uppercase(&self) -> char;
    fn to_lowercase(self) -> impl Iterator<Item = char>; fn to_uppercase(self) -> impl Iterator<Item = char>;
    fn from_u32(value: u32) -> Option<char>; fn from_digit(value: u32, radix: u32) -> Option<char>;
}

// -- Paths, files, processes ------------------------------------------------------------

struct Path; struct PathBuf; struct OsStr; struct OsString; struct Ancestors; struct Components;
enum Component { Prefix(PrefixComponent), RootDir, CurDir, ParentDir, Normal(OsStr) }
struct PrefixComponent; struct StripPrefixError; struct Display;
impl Deref for PathBuf { type Target = Path; }
impl Deref for OsString { type Target = OsStr; }
impl PathBuf {
    fn new() -> PathBuf; fn from<T>(value: T) -> PathBuf; fn push<P>(&mut self, path: P); fn pop(&mut self) -> bool;
    fn as_path(&self) -> &Path; fn into_os_string(self) -> OsString; fn set_extension<S>(&mut self, with: S) -> bool;
    fn set_file_name<S>(&mut self, name: S); fn into_boxed_path(self) -> Box<Path>;
}
impl Path {
    fn new<S>(path: &S) -> &Path; fn as_os_str(&self) -> &OsStr; fn to_str(&self) -> Option<&str>;
    fn to_string_lossy(&self) -> Cow<str>; fn to_path_buf(&self) -> PathBuf; fn parent(&self) -> Option<&Path>;
    fn file_name(&self) -> Option<&OsStr>; fn file_stem(&self) -> Option<&OsStr>; fn extension(&self) -> Option<&OsStr>;
    fn join<P>(&self, path: P) -> PathBuf; fn with_extension<S>(&self, with: S) -> PathBuf;
    fn with_file_name<S>(&self, name: S) -> PathBuf; fn components(&self) -> impl Iterator<Item = Component>;
    fn ancestors(&self) -> impl Iterator<Item = &Path>; fn iter(&self) -> impl Iterator<Item = &OsStr>;
    fn display(&self) -> Display; fn strip_prefix<P>(&self, base: P) -> Result<&Path, StripPrefixError>;
    fn starts_with<P>(&self, base: P) -> bool; fn ends_with<P>(&self, child: P) -> bool;
    fn exists(&self) -> bool; fn try_exists(&self) -> io::Result<bool>; fn is_file(&self) -> bool;
    fn is_dir(&self) -> bool; fn is_symlink(&self) -> bool; fn is_absolute(&self) -> bool;
    fn is_relative(&self) -> bool; fn has_root(&self) -> bool; fn metadata(&self) -> io::Result<Metadata>;
    fn symlink_metadata(&self) -> io::Result<Metadata>; fn canonicalize(&self) -> io::Result<PathBuf>;
    fn read_dir(&self) -> io::Result<ReadDir>; fn read_link(&self) -> io::Result<PathBuf>;
}
impl FromIterator<Component> for PathBuf {}
impl FromIterator<OsStr> for PathBuf {}
impl OsStr {
    fn new<S>(text: &S) -> &OsStr; fn to_str(&self) -> Option<&str>; fn to_string_lossy(&self) -> Cow<str>;
    fn to_os_string(&self) -> OsString; fn is_empty(&self) -> bool; fn len(&self) -> usize;
    fn as_bytes(&self) -> &[u8]; fn from_bytes(bytes: &[u8]) -> &OsStr; fn as_encoded_bytes(&self) -> &[u8];
}
impl OsString {
    fn new() -> OsString; fn from<T>(value: T) -> OsString; fn into_string(self) -> Result<String, OsString>;
    fn push<S>(&mut self, text: S); fn as_os_str(&self) -> &OsStr; fn into_vec(self) -> Vec<u8>;
}
impl Component { fn as_os_str(&self) -> &OsStr; }

struct File; struct OpenOptions; struct Metadata; struct Permissions; struct FileType; struct ReadDir; struct DirEntry;
impl Iterator for ReadDir { type Item = io::Result<DirEntry>; }
impl DirEntry {
    fn path(&self) -> PathBuf; fn file_name(&self) -> OsString; fn metadata(&self) -> io::Result<Metadata>;
    fn file_type(&self) -> io::Result<FileType>;
}
impl Metadata {
    fn len(&self) -> u64; fn is_dir(&self) -> bool; fn is_file(&self) -> bool; fn is_symlink(&self) -> bool;
    fn file_type(&self) -> FileType; fn permissions(&self) -> Permissions; fn modified(&self) -> io::Result<SystemTime>;
    fn accessed(&self) -> io::Result<SystemTime>; fn created(&self) -> io::Result<SystemTime>;
}
impl Permissions {
    fn mode(&self) -> u32; fn set_mode(&mut self, mode: u32); fn readonly(&self) -> bool;
    fn set_readonly(&mut self, readonly: bool); fn from_mode(mode: u32) -> Permissions;
}
impl FileType { fn is_dir(&self) -> bool; fn is_file(&self) -> bool; fn is_symlink(&self) -> bool; }
impl File {
    fn open<P>(path: P) -> io::Result<File>; fn create<P>(path: P) -> io::Result<File>; fn options() -> OpenOptions;
    fn metadata(&self) -> io::Result<Metadata>; fn sync_all(&self) -> io::Result<()>; fn try_clone(&self) -> io::Result<File>;
    fn set_len(&self, n: u64) -> io::Result<()>; fn set_permissions(&self, to: Permissions) -> io::Result<()>;
}
impl OpenOptions {
    fn new() -> OpenOptions; fn read(&mut self, on: bool) -> &mut OpenOptions; fn write(&mut self, on: bool) -> &mut OpenOptions;
    fn append(&mut self, on: bool) -> &mut OpenOptions; fn create(&mut self, on: bool) -> &mut OpenOptions;
    fn create_new(&mut self, on: bool) -> &mut OpenOptions; fn truncate(&mut self, on: bool) -> &mut OpenOptions;
    fn mode(&mut self, mode: u32) -> &mut OpenOptions; fn open<P>(&self, path: P) -> io::Result<File>;
}
mod fs {
    pub fn read<P>(path: P) -> io::Result<Vec<u8>>; pub fn read_to_string<P>(path: P) -> io::Result<String>;
    pub fn write<P, C>(path: P, contents: C) -> io::Result<()>; pub fn read_dir<P>(path: P) -> io::Result<ReadDir>;
    pub fn metadata<P>(path: P) -> io::Result<Metadata>; pub fn symlink_metadata<P>(path: P) -> io::Result<Metadata>;
    pub fn canonicalize<P>(path: P) -> io::Result<PathBuf>; pub fn read_link<P>(path: P) -> io::Result<PathBuf>;
    pub fn create_dir<P>(path: P) -> io::Result<()>; pub fn create_dir_all<P>(path: P) -> io::Result<()>;
    pub fn remove_file<P>(path: P) -> io::Result<()>; pub fn remove_dir<P>(path: P) -> io::Result<()>;
    pub fn remove_dir_all<P>(path: P) -> io::Result<()>; pub fn rename<P, Q>(from: P, to: Q) -> io::Result<()>;
    pub fn copy<P, Q>(from: P, to: Q) -> io::Result<u64>; pub fn exists<P>(path: P) -> io::Result<bool>;
    pub fn set_permissions<P>(path: P, to: Permissions) -> io::Result<()>;
    pub use super::File; pub use super::OpenOptions; pub use super::Metadata; pub use super::DirEntry;
}
mod env {
    pub struct Args; pub struct ArgsOs; pub enum VarError { NotPresent, NotUnicode(OsString) }
    impl Iterator for Args { type Item = String; }
    impl Iterator for ArgsOs { type Item = OsString; }
    pub fn args() -> Args; pub fn args_os() -> ArgsOs; pub fn var<K>(key: K) -> Result<String, VarError>;
    pub fn var_os<K>(key: K) -> Option<OsString>; pub fn vars() -> impl Iterator<Item = (String, String)>;
    pub fn current_dir() -> io::Result<PathBuf>; pub fn current_exe() -> io::Result<PathBuf>;
    pub fn temp_dir() -> PathBuf; pub fn set_current_dir<P>(path: P) -> io::Result<()>;
    pub fn split_paths<T>(paths: &T) -> impl Iterator<Item = PathBuf>; pub fn home_dir() -> Option<PathBuf>;
    pub fn set_var<K, V>(key: K, value: V); pub fn remove_var<K>(key: K);
}

struct Command; struct Child; struct ExitStatus; struct Stdio; struct ExitCode;
struct Output { status: ExitStatus, stdout: Vec<u8>, stderr: Vec<u8> }
impl Command {
    fn new<S>(program: S) -> Command; fn arg<S>(&mut self, arg: S) -> &mut Command; fn args<S>(&mut self, args: S) -> &mut Command;
    fn env<K, V>(&mut self, key: K, value: V) -> &mut Command; fn envs<I>(&mut self, vars: I) -> &mut Command;
    fn env_remove<K>(&mut self, key: K) -> &mut Command; fn env_clear(&mut self) -> &mut Command;
    fn current_dir<P>(&mut self, path: P) -> &mut Command; fn stdin<T>(&mut self, to: T) -> &mut Command;
    fn stdout<T>(&mut self, to: T) -> &mut Command; fn stderr<T>(&mut self, to: T) -> &mut Command;
    fn spawn(&mut self) -> io::Result<Child>; fn output(&mut self) -> io::Result<Output>; fn status(&mut self) -> io::Result<ExitStatus>;
    fn get_program(&self) -> &OsStr; fn get_args(&self) -> impl Iterator<Item = &OsStr>; fn exec(&mut self) -> io::Error;
}
impl Child {
    fn wait(&mut self) -> io::Result<ExitStatus>; fn wait_with_output(self) -> io::Result<Output>; fn kill(&mut self) -> io::Result<()>;
    fn try_wait(&mut self) -> io::Result<Option<ExitStatus>>; fn id(&self) -> u32;
}
impl ExitStatus { fn success(&self) -> bool; fn code(&self) -> Option<i32>; fn signal(&self) -> Option<i32>; }
impl Stdio { fn piped() -> Stdio; fn null() -> Stdio; fn inherit() -> Stdio; }
mod process { pub fn exit(code: i32) -> !; pub fn abort() -> !; pub fn id() -> u32; }

struct Duration; struct Instant; struct SystemTime; struct SystemTimeError;
impl Duration {
    fn from_secs(n: u64) -> Duration; fn from_millis(n: u64) -> Duration; fn from_nanos(n: u64) -> Duration;
    fn from_secs_f64(n: f64) -> Duration; fn as_secs(&self) -> u64; fn as_millis(&self) -> u128; fn as_nanos(&self) -> u128;
    fn as_secs_f64(&self) -> f64; fn as_secs_f32(&self) -> f32; fn subsec_nanos(&self) -> u32; fn as_micros(&self) -> u128;
}
impl Instant { fn now() -> Instant; fn elapsed(&self) -> Duration; fn duration_since(&self, earlier: Instant) -> Duration; }
impl SystemTime {
    fn now() -> SystemTime; fn elapsed(&self) -> Result<Duration, SystemTimeError>;
    fn duration_since(&self, earlier: SystemTime) -> Result<Duration, SystemTimeError>;
    fn checked_sub(&self, time: Duration) -> Option<SystemTime>;
}

pub fn drop<T>(value: T);
mod mem {
    pub fn take<T>(from: &mut T) -> T; pub fn replace<T>(at: &mut T, with: T) -> T; pub fn swap<T>(a: &mut T, b: &mut T);
    pub fn size_of<T>() -> usize; pub fn forget<T>(value: T); pub fn drop<T>(value: T);
}
mod cmp {
    pub fn max<T>(a: T, b: T) -> T; pub fn min<T>(a: T, b: T) -> T;
    pub use super::Ordering; pub use super::Reverse;
}

mod thread {
    pub struct JoinHandle<T>; pub struct Scope; pub struct ScopedJoinHandle<T>; pub struct Builder; pub struct Thread;
    pub fn spawn<T>(f: fn() -> T) -> JoinHandle<T>; pub fn scope<T>(f: fn(&Scope) -> T) -> T; pub fn sleep(time: Duration);
    pub fn current() -> Thread; pub fn available_parallelism() -> io::Result<usize>;
    impl<T> JoinHandle<T> { fn join(self) -> Result<T, Box<dyn Any>>; fn is_finished(&self) -> bool; fn thread(&self) -> &Thread; }
    impl<T> ScopedJoinHandle<T> { fn join(self) -> Result<T, Box<dyn Any>>; }
    impl Scope { fn spawn<T>(&self, f: fn() -> T) -> ScopedJoinHandle<T>; }
    impl Builder { fn new() -> Builder; fn name(self, name: String) -> Builder; fn spawn<T>(self, f: fn() -> T) -> io::Result<JoinHandle<T>>; }
}
mod mpsc {
    pub struct Sender<T>; pub struct SyncSender<T>; pub struct Receiver<T>; pub struct SendError<T>; pub struct RecvError;
    pub fn channel<T>() -> (Sender<T>, Receiver<T>); pub fn sync_channel<T>(n: usize) -> (SyncSender<T>, Receiver<T>);
    impl<T> Sender<T> { fn send(&self, value: T) -> Result<(), SendError<T>>; }
    impl<T> SyncSender<T> { fn send(&self, value: T) -> Result<(), SendError<T>>; }
    impl<T> Receiver<T> {
        fn recv(&self) -> Result<T, RecvError>; fn try_recv(&self) -> Result<T, RecvError>;
        fn recv_timeout(&self, time: Duration) -> Result<T, RecvError>; fn iter(&self) -> impl Iterator<Item = T>;
        fn try_iter(&self) -> impl Iterator<Item = T>;
    }
    impl<T> IntoIterator for Receiver<T> { type Item = T; }
}
struct AtomicBool; struct AtomicUsize; struct AtomicU64; struct AtomicU32;
impl AtomicBool { fn new(value: bool) -> AtomicBool; fn load<O>(&self, order: O) -> bool; fn store<O>(&self, value: bool, order: O); }
impl AtomicUsize { fn new(value: usize) -> AtomicUsize; fn load<O>(&self, order: O) -> usize; }
impl AtomicU64 { fn new(value: u64) -> AtomicU64; fn load<O>(&self, order: O) -> u64; }
impl AtomicU32 { fn new(value: u32) -> AtomicU32; fn load<O>(&self, order: O) -> u32; }

// -- Input, output, formatting ----------------------------------------------------------

mod io {
    pub struct Error; pub enum ErrorKind { NotFound, PermissionDenied, AlreadyExists, BrokenPipe, InvalidInput, InvalidData, Other }
    pub type Result<T> = super::Result<T, Error>;
    pub struct Stdin; pub struct Stdout; pub struct Stderr; pub struct StdinLock; pub struct StdoutLock; pub struct StderrLock;
    pub struct BufReader<R>; pub struct BufWriter<W>; pub struct LineWriter<W>; pub struct Cursor<T>; pub struct Take<R>;
    pub struct Empty; pub struct Sink; pub enum SeekFrom { Start(u64), End(i64), Current(i64) }
    pub trait Read {
        fn read(&mut self, buffer: &mut [u8]) -> Result<usize>; fn read_to_end(&mut self, buffer: &mut Vec<u8>) -> Result<usize>;
        fn read_to_string(&mut self, buffer: &mut String) -> Result<usize>; fn read_exact(&mut self, buffer: &mut [u8]) -> Result<()>;
        fn by_ref(&mut self) -> &mut Self; fn bytes(self) -> impl Iterator<Item = Result<u8>>; fn take(self, n: u64) -> Take<Self>;
    }
    pub trait Write {
        fn write(&mut self, buffer: &[u8]) -> Result<usize>; fn flush(&mut self) -> Result<()>;
        fn write_all(&mut self, buffer: &[u8]) -> Result<()>; fn write_fmt<A>(&mut self, args: A) -> Result<()>;
        fn by_ref(&mut self) -> &mut Self;
    }
    pub trait BufRead: Read {
        fn lines(self) -> impl Iterator<Item = Result<String>>; fn read_line(&mut self, buffer: &mut String) -> Result<usize>;
        fn split(self, by: u8) -> impl Iterator<Item = Result<Vec<u8>>>; fn read_until(&mut self, by: u8, buffer: &mut Vec<u8>) -> Result<usize>;
        fn fill_buf(&mut self) -> Result<&[u8]>; fn consume(&mut self, n: usize);
    }
    pub trait Seek { fn seek(&mut self, to: SeekFrom) -> Result<u64>; fn rewind(&mut self) -> Result<()>; }
    pub trait IsTerminal { fn is_terminal(&self) -> bool; }
    impl<T> IsTerminal for T {}
    impl Error {
        fn kind(&self) -> ErrorKind; fn new<E>(kind: ErrorKind, error: E) -> Error; fn other<E>(error: E) -> Error;
        fn last_os_error() -> Error; fn raw_os_error(&self) -> Option<i32>; fn from<T>(value: T) -> Error;
        fn from_raw_os_error(code: i32) -> Error;
    }
    impl Read for File {} impl Write for File {} impl Seek for File {}
    impl Read for Stdin {} impl Read for StdinLock {} impl BufRead for StdinLock {}
    impl Write for Stdout {} impl Write for StdoutLock {} impl Write for Stderr {} impl Write for StderrLock {}
    impl Write for Vec<u8> {} impl Read for [u8] {} impl BufRead for [u8] {} impl Write for Sink {}
    impl<R> Read for BufReader<R> {} impl<R> BufRead for BufReader<R> {} impl<R> Read for Take<R> {}
    impl<W> Write for BufWriter<W> {} impl<W> Write for LineWriter<W> {}
    impl<T> Read for Cursor<T> {} impl<T> BufRead for Cursor<T> {} impl<T> Write for Cursor<T> {} impl<T> Seek for Cursor<T> {}
    impl Stdin { fn lock(&self) -> StdinLock; fn read_line(&self, buffer: &mut String) -> Result<usize>; fn lines(self) -> impl Iterator<Item = Result<String>>; }
    impl Stdout { fn lock(&self) -> StdoutLock; }
    impl Stderr { fn lock(&self) -> StderrLock; }
    impl<R> BufReader<R> { fn new(inner: R) -> BufReader<R>; fn with_capacity(n: usize, inner: R) -> BufReader<R>; fn get_ref(&self) -> &R; fn into_inner(self) -> R; }
    impl<W> BufWriter<W> { fn new(inner: W) -> BufWriter<W>; fn with_capacity(n: usize, inner: W) -> BufWriter<W>; fn get_ref(&self) -> &W; fn get_mut(&mut self) -> &mut W; fn into_inner(self) -> Result<W>; }
    impl<W> LineWriter<W> { fn new(inner: W) -> LineWriter<W>; }
    impl<T> Cursor<T> { fn new(inner: T) -> Cursor<T>; fn get_ref(&self) -> &T; fn into_inner(self) -> T; fn position(&self) -> u64; fn set_position(&mut self, to: u64); }
    pub fn stdin() -> Stdin; pub fn stdout() -> Stdout; pub fn stderr() -> Stderr; pub fn sink() -> Sink; pub fn empty() -> Empty;
    pub fn copy<R, W>(from: &mut R, to: &mut W) -> Result<u64>; pub fn read_to_string<R>(from: R) -> Result<String>;
}
mod fmt {
    pub struct Error; pub struct Formatter; pub struct Arguments; pub struct DebugStruct; pub struct DebugTuple; pub struct DebugList;
    pub type Result = super::Result<(), Error>;
    pub trait Display { fn fmt(&self, f: &mut Formatter) -> Result; }
    pub trait Debug { fn fmt(&self, f: &mut Formatter) -> Result; }
    pub trait Write { fn write_str(&mut self, text: &str) -> Result; fn write_char(&mut self, c: char) -> Result; fn write_fmt(&mut self, args: Arguments) -> Result; }
    impl Write for String {}
    impl Formatter {
        fn write_str(&mut self, text: &str) -> Result; fn write_fmt(&mut self, args: Arguments) -> Result; fn write_char(&mut self, c: char) -> Result;
        fn pad(&mut self, text: &str) -> Result; fn alternate(&self) -> bool; fn width(&self) -> Option<usize>; fn precision(&self) -> Option<usize>;
        fn debug_struct(&mut self, name: &str) -> DebugStruct; fn debug_tuple(&mut self, name: &str) -> DebugTuple; fn debug_list(&mut self) -> DebugList;
    }
    impl DebugStruct { fn field<T>(&mut self, name: &str, value: &T) -> &mut DebugStruct; fn finish(&mut self) -> Result; }
    impl DebugTuple { fn field<T>(&mut self, value: &T) -> &mut DebugTuple; fn finish(&mut self) -> Result; }
    impl DebugList { fn entries<I>(&mut self, entries: I) -> &mut DebugList; fn entry<T>(&mut self, entry: &T) -> &mut DebugList; fn finish(&mut self) -> Result; }
    pub fn format(args: Arguments) -> String;
}
