// What the engine reads of the C++ standard library: the types whose results lead back to
// a type of the repo, and nothing else. A name that is missing here is only known to be
// outside.
namespace std {
using size_t = unsigned long; using ptrdiff_t = long; using nullptr_t = void*;
using int8_t = signed char; using uint8_t = unsigned char; using int16_t = short;
using uint16_t = unsigned short; using int32_t = int; using uint32_t = unsigned int;
using int64_t = long; using uint64_t = unsigned long; using uintptr_t = unsigned long; using intptr_t = long;

template <class T> class initializer_list {
 public:
  using value_type = T;
  size_t size() const; const T* begin() const; const T* end() const;
};

template <class T> class __iterator {
 public:
  using value_type = T;
  T& operator*() const; T* operator->() const; T& operator[](ptrdiff_t n) const;
  __iterator& operator++(); __iterator operator++(int); __iterator& operator--(); __iterator operator--(int);
  __iterator operator+(ptrdiff_t n) const; __iterator operator-(ptrdiff_t n) const;
  ptrdiff_t operator-(const __iterator& o) const;
  bool operator==(const __iterator& o) const; bool operator!=(const __iterator& o) const;
};
template <class T> __iterator<T> make_move_iterator(__iterator<T> i);

template <class A, class B> struct pair { using first_type = A; using second_type = B; A first; B second; };
template <class A, class B> pair<A, B> make_pair(A a, B b);
template <class... Ts> class tuple {};

template <class C> class char_traits {};
template <class C> class __string {
 public:
  using value_type = C; using iterator = __iterator<C>; using const_iterator = __iterator<const C>;
  using size_type = size_t;
  __string(); __string(const C* s); __string(const C* s, size_t n); __string(size_t n, C c);
  template <class I> __string(I a, I b);
  size_t size() const; size_t length() const; bool empty() const; const C* c_str() const; C* data();
  C& operator[](size_t n); const C& operator[](size_t n) const; C& at(size_t n);
  C& front(); C& back(); const C& front() const; const C& back() const;
  iterator begin(); iterator end(); const_iterator begin() const; const_iterator end() const;
  const_iterator cbegin() const; const_iterator cend() const; iterator rbegin(); iterator rend();
  __string substr(size_t a, size_t n = 0) const;
  template <class T> __string& append(const T& s); template <class T, class U> __string& append(T s, U n);
  template <class T> __string& assign(const T& s); template <class T, class U> __string& assign(T s, U n);
  template <class T> __string& operator=(const T& s); template <class T> __string& operator+=(const T& s);
  template <class T> size_t find(const T& s, size_t p = 0) const;
  template <class T> size_t rfind(const T& s, size_t p = 0) const;
  template <class T> int compare(const T& s) const;
};
using string = __string<char>; using wstring = __string<wchar_t>;
using u8string = __string<char8_t>; using u16string = __string<char16_t>; using u32string = __string<char32_t>;
template <class C, class Tr = void, class A = void> using basic_string = __string<C>;
template <class C> __string<C> operator+(const __string<C>& a, const __string<C>& b);
template <class C> __string<C> operator+(const __string<C>& a, const C* b);
template <class C> __string<C> operator+(const C* a, const __string<C>& b);
template <class C> __string<C> operator+(const __string<C>& a, C b);
template <class T> string to_string(T v);
template <class C> class __view {
 public:
  using value_type = C;
  __view(); __view(const C* s); __view(const C* s, size_t n); __view(const __string<C>& s);
  size_t size() const; size_t length() const; bool empty() const; const C* data() const;
  const C& operator[](size_t n) const; const C& front() const; const C& back() const;
  const C* begin() const; const C* end() const; __view substr(size_t a, size_t n = 0) const;
};
using string_view = __view<char>; using wstring_view = __view<wchar_t>;
template <class C, class Tr = void> using basic_string_view = __view<C>;

class ios_base { public: explicit operator bool() const; bool operator!() const; };
class ostream : public ios_base { public: ostream& write(const char* s, long n); ostream& flush(); };
class istream : public ios_base { public: istream& read(char* s, long n); istream& ignore(); };
class iostream : public istream, public ostream {};
class ofstream : public ostream { public: ofstream(); explicit ofstream(const string& path); };
class ifstream : public istream { public: ifstream(); explicit ifstream(const string& path); };
class fstream : public iostream { public: fstream(); explicit fstream(const string& path); };
class ostringstream : public ostream {
 public: ostringstream(); explicit ostringstream(const string& s); string str() const; void str(const string& s);
};
class istringstream : public istream {
 public: istringstream(); explicit istringstream(const string& s); string str() const; void str(const string& s);
};
class stringstream : public iostream {
 public: stringstream(); explicit stringstream(const string& s); string str() const; void str(const string& s);
};
extern ostream cout; extern ostream cerr; extern ostream clog; extern istream cin;
istream& getline(istream& in, string& to); istream& getline(istream& in, string& to, char end);

template <class T, class A = void> class vector {
 public:
  using value_type = T; using iterator = __iterator<T>; using const_iterator = __iterator<const T>;
  using reference = T&; using const_reference = const T&; using size_type = size_t; using pointer = T*;
  using reverse_iterator = __iterator<T>; using const_reverse_iterator = __iterator<const T>;
  vector(); explicit vector(size_t n); vector(size_t n, const T& v); template <class I> vector(I a, I b);
  vector(initializer_list<T> l);
  size_t size() const; bool empty() const; size_t capacity() const; void clear();
  T& operator[](size_t n); const T& operator[](size_t n) const; T& at(size_t n); const T& at(size_t n) const;
  T& front(); const T& front() const; T& back(); const T& back() const; T* data(); const T* data() const;
  iterator begin(); const_iterator begin() const; iterator end(); const_iterator end() const;
  iterator rbegin(); const_iterator rbegin() const; iterator rend(); const_iterator rend() const;
  const_iterator cbegin() const; const_iterator cend() const;
  void push_back(const T& v); void pop_back(); template <class... As> T& emplace_back(As&&... as);
  template <class I> iterator erase(I i); template <class I> iterator erase(I a, I b);
  template <class I> iterator insert(I i, const T& v);
};
template <class T, class A = void> class deque : public vector<T> { public: void push_front(const T& v); void pop_front(); };
template <class T, class A = void> class list : public vector<T> { public: void push_front(const T& v); void pop_front(); };
template <class T, class A = void> class forward_list : public vector<T> {};
template <class T, size_t N> class array {
 public:
  using value_type = T; using iterator = T*; using const_iterator = const T*;
  size_t size() const; bool empty() const; T& operator[](size_t n); const T& operator[](size_t n) const;
  T& at(size_t n); const T& at(size_t n) const; T& front(); T& back(); T* data(); const T* data() const;
  const T& front() const; const T& back() const;
  T* begin(); T* end(); const T* begin() const; const T* end() const;
};
template <class T, size_t N = 0> class span {
 public:
  using value_type = T;
  size_t size() const; bool empty() const; T& operator[](size_t n) const; T* data() const;
  T* begin() const; T* end() const; T& front() const; T& back() const;
};
template <class T> class stack { public: T& top(); const T& top() const; void push(const T& v); void pop(); bool empty() const; size_t size() const; };
template <class T, class C = void> class queue { public: T& front(); const T& front() const; T& back(); void push(const T& v); void pop(); bool empty() const; size_t size() const; };
template <class T, class C = void, class L = void> class priority_queue { public: const T& top() const; void push(const T& v); void pop(); bool empty() const; size_t size() const; };

template <class T> class __tree {
 public:
  using value_type = T; using iterator = __iterator<T>; using const_iterator = __iterator<const T>;
  using reverse_iterator = __iterator<T>; using const_reverse_iterator = __iterator<const T>;
  size_t size() const; bool empty() const; void clear();
  iterator begin(); const_iterator begin() const; iterator end(); const_iterator end() const;
  iterator rbegin(); const_iterator rbegin() const; iterator rend(); const_iterator rend() const;
  const_iterator cbegin() const; const_iterator cend() const;
  template <class K> iterator find(const K& k); template <class K> const_iterator find(const K& k) const;
  template <class K> iterator lower_bound(const K& k); template <class K> const_iterator lower_bound(const K& k) const;
  template <class K> iterator upper_bound(const K& k); template <class K> const_iterator upper_bound(const K& k) const;
  template <class K> size_t count(const K& k) const; template <class K> bool contains(const K& k) const;
  template <class K> pair<iterator, iterator> equal_range(const K& k);
  template <class I> pair<iterator, bool> insert(const I& v); template <class I> iterator insert(const_iterator h, const I& v);
  template <class... As> pair<iterator, bool> emplace(As&&... as);
  template <class... As> pair<iterator, bool> try_emplace(As&&... as);
  template <class I> iterator erase(I i);
};
template <class K, class V, class C = void, class A = void> class map : public __tree<pair<const K, V>> {
 public:
  using key_type = K; using mapped_type = V;
  template <class Q> V& operator[](const Q& k); template <class Q> V& at(const Q& k); template <class Q> const V& at(const Q& k) const;
};
template <class K, class V, class H = void, class E = void, class A = void> class unordered_map : public map<K, V> {};
template <class K, class V, class C = void, class A = void> class multimap : public __tree<pair<const K, V>> {};
template <class K, class V, class H = void, class E = void, class A = void> class unordered_multimap : public __tree<pair<const K, V>> {};
template <class K, class C = void, class A = void> class set : public __tree<const K> { public: using key_type = K; };
template <class K, class C = void, class A = void> class multiset : public __tree<const K> {};
template <class K, class H = void, class E = void, class A = void> class unordered_set : public __tree<const K> {};
template <class K, class H = void, class E = void, class A = void> class unordered_multiset : public __tree<const K> {};

template <class T, class D = void> class unique_ptr {
 public:
  using element_type = T; using pointer = T*;
  unique_ptr(); unique_ptr(nullptr_t p); explicit unique_ptr(T* p); template <class U> unique_ptr(unique_ptr<U>&& o);
  T& operator*() const; T* operator->() const; T* get() const; T* release(); void reset(T* p = nullptr);
  T& operator[](size_t n) const; explicit operator bool() const; D& get_deleter();
};
template <class T> class shared_ptr {
 public:
  using element_type = T;
  shared_ptr(); shared_ptr(nullptr_t p); template <class U> explicit shared_ptr(U* p); template <class U> shared_ptr(const shared_ptr<U>& o); template <class U> shared_ptr(unique_ptr<U>&& o);
  T& operator*() const; T* operator->() const; T* get() const; void reset(); template <class U> void reset(U* p);
  long use_count() const; explicit operator bool() const;
};
template <class T> class weak_ptr { public: shared_ptr<T> lock() const; bool expired() const; void reset(); };
template <class T> class enable_shared_from_this { public: shared_ptr<T> shared_from_this(); weak_ptr<T> weak_from_this(); };
template <class T, class... As> unique_ptr<T> make_unique(As&&... as);
template <class T, class... As> shared_ptr<T> make_shared(As&&... as);
template <class T, class U> shared_ptr<T> static_pointer_cast(const shared_ptr<U>& p);
template <class T, class U> shared_ptr<T> dynamic_pointer_cast(const shared_ptr<U>& p);
template <class T, class U> shared_ptr<T> const_pointer_cast(const shared_ptr<U>& p);
template <class T> class reference_wrapper { public: T& get() const; operator T&() const; };
template <class T> reference_wrapper<T> ref(T& v);
template <class T> reference_wrapper<const T> cref(const T& v);
template <class T> class optional {
 public:
  using value_type = T;
  optional(); template <class U> optional(U&& v);
  T& operator*(); const T& operator*() const; T* operator->(); const T* operator->() const;
  T& value(); const T& value() const; template <class U> T value_or(U&& v) const; bool has_value() const;
  explicit operator bool() const; void reset(); template <class... As> T& emplace(As&&... as);
};
template <class T> class atomic { public: atomic(); atomic(T v); T load(int o = 0) const; void store(T v, int o = 0); T exchange(T v, int o = 0); operator T() const; T fetch_add(T v, int o = 0); T fetch_sub(T v, int o = 0); };
template <class T> class future { public: T get(); void wait() const; bool valid() const; };
template <class T> class shared_future { public: const T& get() const; };
template <class T> class promise { public: future<T> get_future(); void set_value(const T& v); };
template <class F> class function { public: function(); template <class G> function(G g); explicit operator bool() const; };
template <class M> class unique_lock { public: explicit unique_lock(M& m); void lock(); void unlock(); };
template <class M> class lock_guard { public: explicit lock_guard(M& m); };

template <class T> struct remove_reference { using type = T; };
template <class T> struct remove_reference<T&> { using type = T; };
template <class T> struct remove_reference<T&&> { using type = T; };
template <class T> using remove_reference_t = typename remove_reference<T>::type;
template <class T> struct remove_const { using type = T; };
template <class T> struct remove_const<const T> { using type = T; };
template <class T> using remove_const_t = typename remove_const<T>::type;
template <class T> using remove_cv_t = typename remove_const<T>::type;
template <class T> using remove_cvref_t = typename remove_const<typename remove_reference<T>::type>::type;
template <class T> using decay_t = typename remove_const<typename remove_reference<T>::type>::type;
template <class T> struct decay { using type = typename remove_const<typename remove_reference<T>::type>::type; };
template <class T> struct remove_pointer { using type = T; };
template <class T> struct remove_pointer<T*> { using type = T; };
template <class T> using remove_pointer_t = typename remove_pointer<T>::type;

template <class T> remove_reference_t<T>&& move(T&& v);
template <class T> T&& forward(remove_reference_t<T>& v);
template <class T> const T& as_const(T& v);
template <class T> T* addressof(T& v);
template <class T> T&& declval();
template <class T, class U> T exchange(T& a, U&& b);
template <class T> const T& min(const T& a, const T& b);
template <class T> const T& max(const T& a, const T& b);
template <class T, class F> const T& min(const T& a, const T& b, F f);
template <class T, class F> const T& max(const T& a, const T& b, F f);
template <class T> const T& clamp(const T& v, const T& a, const T& b);
template <class T> void swap(T& a, T& b);
template <class C> auto begin(C& c) -> typename C::iterator;
template <class C> auto end(C& c) -> typename C::iterator;
template <class T> T* begin(T (&a)[]);
template <class T> T* end(T (&a)[]);
template <class I> I next(I i, ptrdiff_t n = 1);
template <class I> I prev(I i, ptrdiff_t n = 1);
template <class I, class T> I find(I a, I b, const T& v);
template <class I, class F> I find_if(I a, I b, F f);
template <class I, class F> I find_if_not(I a, I b, F f);
template <class I, class T> I lower_bound(I a, I b, const T& v);
template <class I, class T, class F> I lower_bound(I a, I b, const T& v, F f);
template <class I, class T> I upper_bound(I a, I b, const T& v);
template <class I, class T, class F> I upper_bound(I a, I b, const T& v, F f);
template <class I> I max_element(I a, I b);
template <class I> I min_element(I a, I b);
template <class I, class F> I max_element(I a, I b, F f);
template <class I, class F> I min_element(I a, I b, F f);
template <class I, class T> I remove(I a, I b, const T& v);
template <class I, class F> I remove_if(I a, I b, F f);
template <class T> T abs(T v);
}
