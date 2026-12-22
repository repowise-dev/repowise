// The public signatures of the .NET types most C# code goes through, for the type engine.
// Written by hand from the public API. No source is copied.
//
// A stub need not be complete: a member it lacks is "not known", never "does not exist".
// Declare one where its return type or a delegate parameter types the code around the call.
// Names are looked up in System, System.Collections.Generic and System.Linq besides the
// namespaces around them.

namespace System
{
    public class Object
    {
        public Object();
        public virtual string ToString();
        public virtual bool Equals(object obj);
        public static bool Equals(object a, object b);
        public virtual int GetHashCode();
        public Type GetType();
        public static bool ReferenceEquals(object a, object b);
        protected object MemberwiseClone();
    }

    public struct Void { }
    public class ValueType { }
    public class Attribute { }
    public class EventArgs { public static readonly EventArgs Empty; }

    public struct Boolean { public static bool Parse(string s); public static bool TryParse(string s, out bool value); public int CompareTo(bool other); }
    public struct Byte { public static byte Parse(string s); public static bool TryParse(string s, out byte value); }
    public struct SByte { }
    public struct Int16 { public static short Parse(string s); public static bool TryParse(string s, out short value); }
    public struct UInt16 { }
    public struct Int32 : IComparable, IComparable<int>, IEquatable<int>
    {
        public const int MaxValue; public const int MinValue;
        public static int Parse(string s); public static int Parse(string s, IFormatProvider provider);
        public static bool TryParse(string s, out int value);
        public int CompareTo(int other); public bool Equals(int other); public string ToString(string format);
    }
    public struct UInt32 { }
    public struct Int64 : IComparable, IComparable<long>, IEquatable<long>
    {
        public const long MaxValue; public const long MinValue;
        public static long Parse(string s); public static bool TryParse(string s, out long value);
        public int CompareTo(long other);
    }
    public struct UInt64 { }
    public struct IntPtr { public static readonly IntPtr Zero; }
    public struct UIntPtr { }
    public struct Single { public static float Parse(string s); }
    public struct Double : IComparable, IComparable<double>
    {
        public const double MaxValue; public const double MinValue;
        public static double Parse(string s); public static double Parse(string s, IFormatProvider provider);
        public static bool TryParse(string s, out double value); public static bool IsNaN(double value);
        public int CompareTo(double other);
    }
    public struct Decimal : IComparable, IComparable<decimal>
    {
        public static decimal Parse(string s); public static bool TryParse(string s, out decimal value);
        public static decimal Round(decimal value); public static decimal Round(decimal value, int decimals);
        public int CompareTo(decimal other);
    }
    public struct Char : IComparable, IComparable<char>
    {
        public static bool IsUpper(char c); public static bool IsLower(char c); public static bool IsDigit(char c);
        public static bool IsLetter(char c); public static bool IsLetterOrDigit(char c); public static bool IsWhiteSpace(char c);
        public static char ToUpper(char c); public static char ToLower(char c);
        public static char ToUpperInvariant(char c); public static char ToLowerInvariant(char c);
        public int CompareTo(char other);
    }

    public class String : IEnumerable<char>, IComparable, IComparable<string>, IEquatable<string>
    {
        public static readonly string Empty;
        public int Length { get; }
        public char this[int index] { get; }
        public String(char c, int count);
        public String(char[] value);
        public static string Join(string separator, params string[] values);
        public static string Join(string separator, params object[] values);
        public static string Join(string separator, IEnumerable<string> values);
        public static string Join<T>(string separator, IEnumerable<T> values);
        public static string Format(string format, params object[] args);
        public static string Format(IFormatProvider provider, string format, params object[] args);
        public static string Concat(params string[] values);
        public static string Concat(params object[] values);
        public static string Concat(IEnumerable<string> values);
        public static bool IsNullOrEmpty(string value);
        public static bool IsNullOrWhiteSpace(string value);
        public static int Compare(string a, string b);
        public static int Compare(string a, string b, StringComparison comparison);
        public static bool Equals(string a, string b);
        public static bool Equals(string a, string b, StringComparison comparison);
        public bool Equals(string value);
        public bool Equals(string value, StringComparison comparison);
        public int CompareTo(string other);
        public string[] Split(params char[] separators);
        public string[] Split(char separator, int count);
        public string[] Split(char separator, StringSplitOptions options);
        public string[] Split(string separator, StringSplitOptions options);
        public string[] Split(char[] separators, StringSplitOptions options);
        public string[] Split(string[] separators, StringSplitOptions options);
        public string Substring(int start);
        public string Substring(int start, int length);
        public string Trim(); public string Trim(params char[] chars);
        public string TrimEnd(params char[] chars); public string TrimStart(params char[] chars);
        public string ToUpper(); public string ToLower(); public string ToUpperInvariant(); public string ToLowerInvariant();
        public string Replace(string a, string b); public string Replace(char a, char b);
        public string Replace(string a, string b, StringComparison comparison);
        public bool StartsWith(string value); public bool StartsWith(char value); public bool StartsWith(string value, StringComparison comparison);
        public bool EndsWith(string value); public bool EndsWith(char value); public bool EndsWith(string value, StringComparison comparison);
        public bool Contains(string value); public bool Contains(char value); public bool Contains(string value, StringComparison comparison);
        public int IndexOf(string value); public int IndexOf(char value); public int IndexOf(string value, StringComparison comparison);
        public int IndexOf(string value, int start); public int IndexOf(char value, int start);
        public int LastIndexOf(string value); public int LastIndexOf(char value);
        public string Insert(int index, string value); public string Remove(int start); public string Remove(int start, int count);
        public string PadLeft(int width); public string PadLeft(int width, char c);
        public string PadRight(int width); public string PadRight(int width, char c);
        public char[] ToCharArray(); public string Normalize();
    }
    public enum StringComparison { CurrentCulture, CurrentCultureIgnoreCase, InvariantCulture, InvariantCultureIgnoreCase, Ordinal, OrdinalIgnoreCase }
    public enum StringSplitOptions { None, RemoveEmptyEntries, TrimEntries }
    public class StringComparer : IComparer<string>, IEqualityComparer<string>
    {
        public static StringComparer Ordinal { get; } public static StringComparer OrdinalIgnoreCase { get; }
        public static StringComparer InvariantCulture { get; } public static StringComparer InvariantCultureIgnoreCase { get; }
        public static StringComparer CurrentCulture { get; } public static StringComparer CurrentCultureIgnoreCase { get; }
        public int Compare(string a, string b); public bool Equals(string a, string b); public int GetHashCode(string value);
    }

    public class Array : Collections.IList, ICloneable
    {
        public int Length { get; } public int Rank { get; }
        public static T[] Empty<T>();
        public static int IndexOf<T>(T[] array, T value);
        public static void ForEach<T>(T[] array, Action<T> action);
        public static T Find<T>(T[] array, Predicate<T> match);
        public static T[] FindAll<T>(T[] array, Predicate<T> match);
        public static int FindIndex<T>(T[] array, Predicate<T> match);
        public static bool Exists<T>(T[] array, Predicate<T> match);
        public static bool TrueForAll<T>(T[] array, Predicate<T> match);
        public static TOut[] ConvertAll<TIn, TOut>(TIn[] array, Converter<TIn, TOut> converter);
        public static void Sort<T>(T[] array); public static void Sort<T>(T[] array, Comparison<T> comparison);
        public static void Reverse<T>(T[] array); public static void Resize<T>(ref T[] array, int size); public static void Fill<T>(T[] array, T value);
        public static void Copy(Array source, Array target, int length);
        public static void Copy(Array source, int from, Array target, int to, int length);
        public static void Clear(Array array, int index, int length);
        public static Array CreateInstance(Type type, int length);
        public object GetValue(int index); public void SetValue(object value, int index);
        public int GetLength(int dimension); public object Clone(); public void CopyTo(Array array, int index);
    }

    public class Type : Reflection.MemberInfo
    {
        public static readonly Type[] EmptyTypes;
        public string FullName { get; } public string Namespace { get; } public string AssemblyQualifiedName { get; }
        public Reflection.Assembly Assembly { get; } public Type BaseType { get; } public Type UnderlyingSystemType { get; }
        public Guid GUID { get; } public Type[] GenericTypeArguments { get; } public RuntimeTypeHandle TypeHandle { get; }
        public bool IsGenericType { get; } public bool IsGenericTypeDefinition { get; } public bool IsConstructedGenericType { get; }
        public bool IsGenericParameter { get; } public bool ContainsGenericParameters { get; }
        public bool IsValueType { get; } public bool IsInterface { get; } public bool IsArray { get; } public bool IsEnum { get; }
        public bool IsClass { get; } public bool IsAbstract { get; } public bool IsSealed { get; } public bool IsPrimitive { get; }
        public bool IsPublic { get; } public bool IsNested { get; } public bool IsNotPublic { get; } public bool IsByRef { get; }
        public static Type GetType(string name); public static Type GetType(string name, bool throwOnError);
        public Type GetElementType(); public Type GetGenericTypeDefinition(); public Type MakeGenericType(params Type[] arguments);
        public Type MakeArrayType(); public Type[] GetGenericArguments(); public Type[] GetGenericParameterConstraints();
        public Type[] GetInterfaces(); public Type GetInterface(string name); public Type GetNestedType(string name);
        public bool IsAssignableFrom(Type type); public bool IsAssignableTo(Type type); public bool IsSubclassOf(Type type);
        public bool IsInstanceOfType(object value);
        public Reflection.MethodInfo GetMethod(string name);
        public Reflection.MethodInfo GetMethod(string name, Type[] types);
        public Reflection.MethodInfo GetMethod(string name, Reflection.BindingFlags flags);
        public Reflection.MethodInfo[] GetMethods(); public Reflection.MethodInfo[] GetMethods(Reflection.BindingFlags flags);
        public Reflection.PropertyInfo GetProperty(string name);
        public Reflection.PropertyInfo GetProperty(string name, Reflection.BindingFlags flags);
        public Reflection.PropertyInfo[] GetProperties(); public Reflection.PropertyInfo[] GetProperties(Reflection.BindingFlags flags);
        public Reflection.FieldInfo GetField(string name); public Reflection.FieldInfo GetField(string name, Reflection.BindingFlags flags);
        public Reflection.FieldInfo[] GetFields(); public Reflection.FieldInfo[] GetFields(Reflection.BindingFlags flags);
        public Reflection.ConstructorInfo GetConstructor(Type[] types);
        public Reflection.ConstructorInfo[] GetConstructors(); public Reflection.ConstructorInfo[] GetConstructors(Reflection.BindingFlags flags);
        public Reflection.MemberInfo[] GetMember(string name); public Reflection.MemberInfo[] GetMember(string name, Reflection.BindingFlags flags);
        public Reflection.MemberInfo[] GetMembers(); public Reflection.MemberInfo[] GetMembers(Reflection.BindingFlags flags);
    }
    public struct RuntimeTypeHandle { }

    public class Exception
    {
        public Exception(); public Exception(string message); public Exception(string message, Exception inner);
        public string Message { get; } public Exception InnerException { get; } public string StackTrace { get; }
        public string Source { get; set; } public Collections.IDictionary Data { get; } public int HResult { get; set; }
        public Reflection.MethodBase TargetSite { get; }
        public Exception GetBaseException();
    }
    public class SystemException : Exception { public SystemException(); public SystemException(string message); public SystemException(string message, Exception inner); }
    public class ApplicationException : Exception { public ApplicationException(); public ApplicationException(string message); public ApplicationException(string message, Exception inner); }
    public class ArgumentException : SystemException
    {
        public ArgumentException(); public ArgumentException(string message); public ArgumentException(string message, Exception inner);
        public ArgumentException(string message, string name); public ArgumentException(string message, string name, Exception inner);
        public string ParamName { get; }
        public static void ThrowIfNullOrEmpty(string value, string name = null);
        public static void ThrowIfNullOrWhiteSpace(string value, string name = null);
    }
    public class ArgumentNullException : ArgumentException
    {
        public ArgumentNullException(); public ArgumentNullException(string name); public ArgumentNullException(string name, string message);
        public static void ThrowIfNull(object value, string name = null);
    }
    public class ArgumentOutOfRangeException : ArgumentException
    {
        public ArgumentOutOfRangeException(); public ArgumentOutOfRangeException(string name); public ArgumentOutOfRangeException(string name, string message);
        public ArgumentOutOfRangeException(string name, object value, string message);
    }
    public class ArithmeticException : SystemException { public ArithmeticException(); public ArithmeticException(string message); }
    public class DivideByZeroException : ArithmeticException { public DivideByZeroException(); public DivideByZeroException(string message); }
    public class FormatException : SystemException { public FormatException(); public FormatException(string message); public FormatException(string message, Exception inner); }
    public class IndexOutOfRangeException : SystemException { public IndexOutOfRangeException(); public IndexOutOfRangeException(string message); }
    public class InvalidCastException : SystemException { public InvalidCastException(); public InvalidCastException(string message); public InvalidCastException(string message, Exception inner); }
    public class InvalidOperationException : SystemException { public InvalidOperationException(); public InvalidOperationException(string message); public InvalidOperationException(string message, Exception inner); }
    public class NotImplementedException : SystemException { public NotImplementedException(); public NotImplementedException(string message); }
    public class NotSupportedException : SystemException { public NotSupportedException(); public NotSupportedException(string message); public NotSupportedException(string message, Exception inner); }
    public class NullReferenceException : SystemException { public NullReferenceException(); public NullReferenceException(string message); }
    public class ObjectDisposedException : InvalidOperationException { public ObjectDisposedException(string name); public ObjectDisposedException(string name, string message); }
    public class OperationCanceledException : SystemException
    {
        public OperationCanceledException(); public OperationCanceledException(string message); public OperationCanceledException(string message, Exception inner);
        public OperationCanceledException(Threading.CancellationToken token);
        public Threading.CancellationToken CancellationToken { get; }
    }
    public class TimeoutException : SystemException { public TimeoutException(); public TimeoutException(string message); public TimeoutException(string message, Exception inner); }
    public class AggregateException : Exception
    {
        public AggregateException(); public AggregateException(string message); public AggregateException(params Exception[] inner); public AggregateException(IEnumerable<Exception> inner);
        public Collections.ObjectModel.ReadOnlyCollection<Exception> InnerExceptions { get; }
        public AggregateException Flatten(); public void Handle(Func<Exception, bool> predicate);
    }

    public class Enum : ValueType
    {
        public static string[] GetNames(Type type); public static Array GetValues(Type type); public static T[] GetValues<T>(); public static string GetName(Type type, object value);
        public static bool TryParse<T>(string value, out T result); public static bool TryParse<T>(string value, bool ignoreCase, out T result);
        public static object Parse(Type type, string value); public static object Parse(Type type, string value, bool ignoreCase);
        public static T Parse<T>(string value); public static T Parse<T>(string value, bool ignoreCase);
        public static bool IsDefined(Type type, object value); public static Type GetUnderlyingType(Type type); public static object ToObject(Type type, object value);
        public bool HasFlag(Enum flag);
    }
    public class Delegate
    {
        public Reflection.MethodInfo Method { get; } public object Target { get; }
        public object DynamicInvoke(params object[] args); public Delegate[] GetInvocationList();
        public static Delegate Combine(Delegate a, Delegate b); public static Delegate CreateDelegate(Type type, Reflection.MethodInfo method);
    }

    public interface IDisposable { void Dispose(); }
    public interface IAsyncDisposable { Threading.Tasks.ValueTask DisposeAsync(); }
    public interface ICloneable { object Clone(); }
    public interface IComparable { int CompareTo(object other); }
    public interface IComparable<in T> { int CompareTo(T other); }
    public interface IEquatable<T> { bool Equals(T other); }
    public interface IFormatProvider { object GetFormat(Type type); }
    public interface IFormattable { string ToString(string format, IFormatProvider provider); }
    public interface IServiceProvider { object GetService(Type type); }
    public interface IObserver<in T> { void OnNext(T value); void OnError(Exception error); void OnCompleted(); }
    public interface IObservable<out T> { IDisposable Subscribe(IObserver<T> observer); }
    public interface IProgress<in T> { void Report(T value); }

    public delegate void Action();
    public delegate void Action<in T>(T a);
    public delegate void Action<in T1, in T2>(T1 a, T2 b);
    public delegate void Action<in T1, in T2, in T3>(T1 a, T2 b, T3 c);
    public delegate void Action<in T1, in T2, in T3, in T4>(T1 a, T2 b, T3 c, T4 d);
    public delegate void Action<in T1, in T2, in T3, in T4, in T5>(T1 a, T2 b, T3 c, T4 d, T5 e);
    public delegate void Action<in T1, in T2, in T3, in T4, in T5, in T6>(T1 a, T2 b, T3 c, T4 d, T5 e, T6 f);
    public delegate void Action<in T1, in T2, in T3, in T4, in T5, in T6, in T7>(T1 a, T2 b, T3 c, T4 d, T5 e, T6 f, T7 g);
    public delegate void Action<in T1, in T2, in T3, in T4, in T5, in T6, in T7, in T8>(T1 a, T2 b, T3 c, T4 d, T5 e, T6 f, T7 g, T8 h);
    public delegate R Func<out R>();
    public delegate R Func<in T, out R>(T a);
    public delegate R Func<in T1, in T2, out R>(T1 a, T2 b);
    public delegate R Func<in T1, in T2, in T3, out R>(T1 a, T2 b, T3 c);
    public delegate R Func<in T1, in T2, in T3, in T4, out R>(T1 a, T2 b, T3 c, T4 d);
    public delegate R Func<in T1, in T2, in T3, in T4, in T5, out R>(T1 a, T2 b, T3 c, T4 d, T5 e);
    public delegate R Func<in T1, in T2, in T3, in T4, in T5, in T6, out R>(T1 a, T2 b, T3 c, T4 d, T5 e, T6 f);
    public delegate R Func<in T1, in T2, in T3, in T4, in T5, in T6, in T7, out R>(T1 a, T2 b, T3 c, T4 d, T5 e, T6 f, T7 g);
    public delegate R Func<in T1, in T2, in T3, in T4, in T5, in T6, in T7, in T8, out R>(T1 a, T2 b, T3 c, T4 d, T5 e, T6 f, T7 g, T8 h);
    public delegate bool Predicate<in T>(T value);
    public delegate int Comparison<in T>(T a, T b);
    public delegate TOut Converter<in TIn, out TOut>(TIn value);
    public delegate void EventHandler(object sender, EventArgs e);
    public delegate void EventHandler<TArgs>(object sender, TArgs e);
    public delegate void AsyncCallback(IAsyncResult result);
    public interface IAsyncResult { object AsyncState { get; } bool IsCompleted { get; } }

    public struct Nullable<T> where T : struct { public Nullable(T value); public T Value { get; } public bool HasValue { get; } public T GetValueOrDefault(); public T GetValueOrDefault(T other); }
    public static class Nullable { public static Type GetUnderlyingType(Type type); }
    public class Lazy<T>
    {
        public Lazy(); public Lazy(Func<T> factory); public Lazy(Func<T> factory, bool threadSafe); public Lazy(Func<T> factory, Threading.LazyThreadSafetyMode mode);
        public T Value { get; } public bool IsValueCreated { get; }
    }
    public class WeakReference<T> { public WeakReference(T target); public bool TryGetTarget(out T target); }
    public class Progress<T> : IProgress<T> { public Progress(Action<T> handler); }

    public static class Tuple
    {
        public static Tuple<T1> Create<T1>(T1 a); public static Tuple<T1, T2> Create<T1, T2>(T1 a, T2 b);
        public static Tuple<T1, T2, T3> Create<T1, T2, T3>(T1 a, T2 b, T3 c); public static Tuple<T1, T2, T3, T4> Create<T1, T2, T3, T4>(T1 a, T2 b, T3 c, T4 d);
    }
    public class Tuple<T1> { public Tuple(T1 a); public T1 Item1 { get; } }
    public class Tuple<T1, T2> { public Tuple(T1 a, T2 b); public T1 Item1 { get; } public T2 Item2 { get; } }
    public class Tuple<T1, T2, T3> { public Tuple(T1 a, T2 b, T3 c); public T1 Item1 { get; } public T2 Item2 { get; } public T3 Item3 { get; } }
    public class Tuple<T1, T2, T3, T4> { public Tuple(T1 a, T2 b, T3 c, T4 d); public T1 Item1 { get; } public T2 Item2 { get; } public T3 Item3 { get; } public T4 Item4 { get; } }

    public struct TimeSpan : IComparable, IComparable<TimeSpan>
    {
        public static readonly TimeSpan Zero; public static readonly TimeSpan MaxValue; public static readonly TimeSpan MinValue;
        public TimeSpan(long ticks); public TimeSpan(int hours, int minutes, int seconds); public TimeSpan(int days, int hours, int minutes, int seconds);
        public static TimeSpan FromTicks(long value); public static TimeSpan FromMilliseconds(double value); public static TimeSpan FromSeconds(double value);
        public static TimeSpan FromMinutes(double value); public static TimeSpan FromHours(double value); public static TimeSpan FromDays(double value);
        public static TimeSpan Parse(string s);
        public long Ticks { get; } public int Days { get; } public int Hours { get; } public int Minutes { get; } public int Seconds { get; } public int Milliseconds { get; }
        public double TotalMilliseconds { get; } public double TotalSeconds { get; } public double TotalMinutes { get; } public double TotalHours { get; } public double TotalDays { get; }
        public TimeSpan Add(TimeSpan other); public TimeSpan Subtract(TimeSpan other); public TimeSpan Negate(); public TimeSpan Duration(); public int CompareTo(TimeSpan other);
        public static TimeSpan operator +(TimeSpan a, TimeSpan b); public static TimeSpan operator -(TimeSpan a, TimeSpan b);
        public static TimeSpan operator *(TimeSpan a, double b); public static TimeSpan operator /(TimeSpan a, double b);
    }
    public struct DateTime : IComparable, IComparable<DateTime>
    {
        public static readonly DateTime MinValue; public static readonly DateTime MaxValue; public static readonly DateTime UnixEpoch;
        public static DateTime Now { get; } public static DateTime UtcNow { get; } public static DateTime Today { get; }
        public DateTime(long ticks); public DateTime(int year, int month, int day); public DateTime(int year, int month, int day, int hour, int minute, int second);
        public static DateTime Parse(string s); public static DateTime Parse(string s, IFormatProvider provider); public static bool TryParse(string s, out DateTime value);
        public int Year { get; } public int Month { get; } public int Day { get; } public int Hour { get; } public int Minute { get; } public int Second { get; }
        public long Ticks { get; } public DateTime Date { get; } public TimeSpan TimeOfDay { get; } public DayOfWeek DayOfWeek { get; }
        public DateTime Add(TimeSpan value); public DateTime AddTicks(long value); public DateTime AddMilliseconds(double value); public DateTime AddSeconds(double value); public DateTime AddMinutes(double value);
        public DateTime AddHours(double value); public DateTime AddDays(double value); public DateTime AddMonths(int value); public DateTime AddYears(int value);
        public TimeSpan Subtract(DateTime other); public DateTime Subtract(TimeSpan value);
        public DateTime ToUniversalTime(); public DateTime ToLocalTime(); public string ToString(string format); public int CompareTo(DateTime other);
        public static TimeSpan operator -(DateTime a, DateTime b); public static DateTime operator -(DateTime a, TimeSpan b); public static DateTime operator +(DateTime a, TimeSpan b);
    }
    public enum DayOfWeek { Sunday, Monday, Tuesday, Wednesday, Thursday, Friday, Saturday }
    public struct DateTimeOffset : IComparable, IComparable<DateTimeOffset>
    {
        public static readonly DateTimeOffset MinValue; public static readonly DateTimeOffset MaxValue;
        public static DateTimeOffset Now { get; } public static DateTimeOffset UtcNow { get; }
        public DateTimeOffset(DateTime value); public DateTimeOffset(DateTime value, TimeSpan offset); public DateTimeOffset(long ticks, TimeSpan offset);
        public static DateTimeOffset Parse(string s); public static DateTimeOffset FromUnixTimeSeconds(long value);
        public DateTime DateTime { get; } public DateTime UtcDateTime { get; } public DateTime Date { get; } public TimeSpan Offset { get; } public long Ticks { get; } public long UtcTicks { get; }
        public DateTimeOffset Add(TimeSpan value); public DateTimeOffset AddTicks(long value); public DateTimeOffset AddMilliseconds(double value); public DateTimeOffset AddSeconds(double value);
        public DateTimeOffset AddMinutes(double value); public DateTimeOffset AddHours(double value); public DateTimeOffset AddDays(double value);
        public TimeSpan Subtract(DateTimeOffset other); public DateTimeOffset Subtract(TimeSpan value); public long ToUnixTimeSeconds(); public long ToUnixTimeMilliseconds();
        public static TimeSpan operator -(DateTimeOffset a, DateTimeOffset b); public static DateTimeOffset operator -(DateTimeOffset a, TimeSpan b); public static DateTimeOffset operator +(DateTimeOffset a, TimeSpan b);
    }
    public class TimeProvider { public static TimeProvider System { get; } public virtual DateTimeOffset GetUtcNow(); public DateTimeOffset GetLocalNow(); public virtual long GetTimestamp(); public TimeSpan GetElapsedTime(long start); public TimeSpan GetElapsedTime(long start, long end); }
    public struct Guid : IComparable, IComparable<Guid>, IEquatable<Guid>
    {
        public static readonly Guid Empty; public Guid(string s); public Guid(byte[] bytes);
        public static Guid NewGuid(); public static Guid Parse(string s); public static bool TryParse(string s, out Guid value);
        public byte[] ToByteArray(); public string ToString(string format);
    }
    public class Uri
    {
        public Uri(string uri); public Uri(string uri, UriKind kind); public Uri(Uri root, string relative);
        public string AbsoluteUri { get; } public string AbsolutePath { get; } public string Host { get; } public string Query { get; } public string Scheme { get; } public int Port { get; }
        public static bool TryCreate(string uri, UriKind kind, out Uri value);
    }
    public enum UriKind { RelativeOrAbsolute, Absolute, Relative }
    public class Version : IComparable, IComparable<Version> { public Version(string s); public Version(int major, int minor); public int Major { get; } public int Minor { get; } public int Build { get; } public static Version Parse(string s); public int CompareTo(Version other); }
    public class Random { public static Random Shared { get; } public Random(); public Random(int seed); public int Next(); public int Next(int max); public int Next(int min, int max); public double NextDouble(); public void NextBytes(byte[] buffer); }

    public static class Activator
    {
        public static object CreateInstance(Type type); public static object CreateInstance(Type type, bool nonPublic); public static object CreateInstance(Type type, params object[] args);
        public static T CreateInstance<T>();
    }
    public static class Console
    {
        public static IO.TextWriter Out { get; } public static IO.TextWriter Error { get; } public static IO.TextReader In { get; }
        public static void WriteLine(); public static void WriteLine(string value); public static void WriteLine(object value); public static void WriteLine(string format, params object[] args);
        public static void Write(string value); public static void Write(object value); public static void Write(string format, params object[] args);
        public static string ReadLine();
    }
    public static class Convert
    {
        public static int ToInt32(object value); public static long ToInt64(object value); public static bool ToBoolean(object value); public static double ToDouble(object value);
        public static decimal ToDecimal(object value); public static string ToString(object value); public static DateTime ToDateTime(object value); public static byte ToByte(object value);
        public static object ChangeType(object value, Type type); public static object ChangeType(object value, Type type, IFormatProvider provider);
        public static string ToBase64String(byte[] bytes); public static byte[] FromBase64String(string s);
    }
    public static class Math
    {
        public static int Abs(int value); public static long Abs(long value); public static double Abs(double value); public static decimal Abs(decimal value);
        public static int Max(int a, int b); public static long Max(long a, long b); public static double Max(double a, double b); public static decimal Max(decimal a, decimal b);
        public static int Min(int a, int b); public static long Min(long a, long b); public static double Min(double a, double b); public static decimal Min(decimal a, decimal b);
        public static double Ceiling(double value); public static decimal Ceiling(decimal value); public static double Floor(double value); public static decimal Floor(decimal value);
        public static double Round(double value); public static double Round(double value, int digits); public static decimal Round(decimal value); public static decimal Round(decimal value, int digits);
        public static double Pow(double a, double b); public static double Sqrt(double value); public static double Log(double value); public static double Exp(double value);
    }
    public static class Environment { public static string NewLine { get; } public static string MachineName { get; } public static int ProcessorCount { get; } public static int TickCount { get; } public static string CurrentDirectory { get; } public static string GetEnvironmentVariable(string name); }
    public static class GC { public static void SuppressFinalize(object value); public static void Collect(); public static void KeepAlive(object value); }
    public struct HashCode { public void Add<T>(T value); public int ToHashCode(); public static int Combine<T1>(T1 a); public static int Combine<T1, T2>(T1 a, T2 b); public static int Combine<T1, T2, T3>(T1 a, T2 b, T3 c); }
    public struct Index { public int Value { get; } public bool IsFromEnd { get; } }
    public struct Range { public Index Start { get; } public Index End { get; } }
    public struct Span<T> { public Span(T[] array); public int Length { get; } public T this[int index] { get; } public Span<T> Slice(int start); public Span<T> Slice(int start, int length); public T[] ToArray(); public void Clear(); public Enumerator GetEnumerator(); public struct Enumerator { public T Current { get; } } }
    public struct ReadOnlySpan<T> { public ReadOnlySpan(T[] array); public int Length { get; } public bool IsEmpty { get; } public T this[int index] { get; } public ReadOnlySpan<T> Slice(int start); public ReadOnlySpan<T> Slice(int start, int length); public T[] ToArray(); public Enumerator GetEnumerator(); public struct Enumerator { public T Current { get; } } }
    public struct Memory<T> { public int Length { get; } public Span<T> Span { get; } public T[] ToArray(); }
    public struct ReadOnlyMemory<T> { public int Length { get; } public ReadOnlySpan<T> Span { get; } public T[] ToArray(); }
}

namespace System.IO
{
    public class Stream : IDisposable, IAsyncDisposable { public static readonly Stream Null; public long Length { get; } public long Position { get; set; } public bool CanRead { get; } public void CopyTo(Stream target); public Threading.Tasks.Task CopyToAsync(Stream target); public void Flush(); public void Dispose(); public Threading.Tasks.ValueTask DisposeAsync(); }
    public class MemoryStream : Stream { public MemoryStream(); public MemoryStream(byte[] buffer); public byte[] ToArray(); }
    public class TextReader : IDisposable { public virtual string ReadLine(); public virtual string ReadToEnd(); public Threading.Tasks.Task<string> ReadLineAsync(); public Threading.Tasks.Task<string> ReadToEndAsync(); public void Dispose(); }
    public class StringReader : TextReader { public StringReader(string s); }
    public class StreamReader : TextReader { public StreamReader(Stream stream); public StreamReader(string path); }
    public class TextWriter : IDisposable { public virtual void Write(string value); public virtual void WriteLine(string value); public virtual void WriteLine(); public virtual void Flush(); public void Dispose(); }
    public class StringWriter : TextWriter { public StringWriter(); public Text.StringBuilder GetStringBuilder(); }
    public class StreamWriter : TextWriter { public StreamWriter(Stream stream); public StreamWriter(string path); }
    public static class File { public static bool Exists(string path); public static string ReadAllText(string path); public static string[] ReadAllLines(string path); public static byte[] ReadAllBytes(string path); public static void WriteAllText(string path, string text); public static void Delete(string path); public static Threading.Tasks.Task<string> ReadAllTextAsync(string path); }
    public static class Directory { public static bool Exists(string path); public static DirectoryInfo CreateDirectory(string path); public static string[] GetFiles(string path); public static string GetCurrentDirectory(); }
    public class FileSystemInfo { public string Name { get; } public string FullName { get; } public bool Exists { get; } public string Extension { get; } }
    public class FileInfo : FileSystemInfo { public FileInfo(string path); public DirectoryInfo Directory { get; } public long Length { get; } }
    public class DirectoryInfo : FileSystemInfo { public DirectoryInfo(string path); public DirectoryInfo Parent { get; } public FileInfo[] GetFiles(); public DirectoryInfo[] GetDirectories(); }
    public static class Path { public static string Combine(params string[] parts); public static string GetFileName(string path); public static string GetFileNameWithoutExtension(string path); public static string GetExtension(string path); public static string GetDirectoryName(string path); public static string GetFullPath(string path); public static string GetTempPath(); }
}

namespace System.Globalization
{
    public class CultureInfo : IFormatProvider { public CultureInfo(string name); public static CultureInfo CurrentCulture { get; set; } public static CultureInfo CurrentUICulture { get; set; } public static CultureInfo InvariantCulture { get; } public string Name { get; } public string TwoLetterISOLanguageName { get; } public CultureInfo Parent { get; } public bool IsNeutralCulture { get; } public object GetFormat(Type type); }
}

namespace System.Reflection
{
    public enum BindingFlags { Default, IgnoreCase, DeclaredOnly, Instance, Static, Public, NonPublic, FlattenHierarchy }
    public class MemberInfo { public string Name { get; } public Type DeclaringType { get; } public Type ReflectedType { get; } public Module Module { get; } public object[] GetCustomAttributes(bool inherit); public object[] GetCustomAttributes(Type type, bool inherit); public bool IsDefined(Type type, bool inherit); }
    public class MethodBase : MemberInfo
    {
        public bool IsPublic { get; } public bool IsPrivate { get; } public bool IsStatic { get; } public bool IsAbstract { get; } public bool IsVirtual { get; } public bool IsFinal { get; } public bool IsSpecialName { get; }
        public bool IsGenericMethod { get; } public bool IsGenericMethodDefinition { get; } public bool ContainsGenericParameters { get; }
        public ParameterInfo[] GetParameters(); public Type[] GetGenericArguments(); public object Invoke(object target, object[] args);
    }
    public class MethodInfo : MethodBase { public Type ReturnType { get; } public MethodInfo MakeGenericMethod(params Type[] types); public MethodInfo GetGenericMethodDefinition(); public MethodInfo GetBaseDefinition(); public Delegate CreateDelegate(Type type); public Delegate CreateDelegate(Type type, object target); }
    public class ConstructorInfo : MethodBase { public object Invoke(object[] args); }
    public class ParameterInfo { public string Name { get; } public Type ParameterType { get; } public MemberInfo Member { get; } public int Position { get; } public bool IsOptional { get; } public bool HasDefaultValue { get; } public object DefaultValue { get; } }
    public class PropertyInfo : MemberInfo
    {
        public Type PropertyType { get; } public bool CanRead { get; } public bool CanWrite { get; } public MethodInfo GetMethod { get; } public MethodInfo SetMethod { get; }
        public MethodInfo GetGetMethod(); public MethodInfo GetGetMethod(bool nonPublic); public MethodInfo GetSetMethod(); public MethodInfo GetSetMethod(bool nonPublic); public ParameterInfo[] GetIndexParameters();
        public object GetValue(object target); public object GetValue(object target, object[] index); public void SetValue(object target, object value); public void SetValue(object target, object value, object[] index);
    }
    public class FieldInfo : MemberInfo { public Type FieldType { get; } public bool IsPublic { get; } public bool IsStatic { get; } public bool IsInitOnly { get; } public bool IsLiteral { get; } public object GetValue(object target); public void SetValue(object target, object value); }
    public class TypeInfo : Type { public IEnumerable<ConstructorInfo> DeclaredConstructors { get; } public IEnumerable<MethodInfo> DeclaredMethods { get; } public IEnumerable<PropertyInfo> DeclaredProperties { get; } public IEnumerable<FieldInfo> DeclaredFields { get; } public IEnumerable<Type> ImplementedInterfaces { get; } public Type AsType(); }
    public class Module { public Assembly Assembly { get; } public string Name { get; } }
    public class AssemblyName { public string Name { get; } public Version Version { get; } }
    public class Assembly
    {
        public string FullName { get; } public string Location { get; } public bool IsDynamic { get; } public IEnumerable<Type> ExportedTypes { get; } public IEnumerable<TypeInfo> DefinedTypes { get; }
        public static Assembly Load(string name); public static Assembly LoadFrom(string path); public static Assembly GetExecutingAssembly(); public static Assembly GetEntryAssembly(); public static Assembly GetCallingAssembly(); public static Assembly GetAssembly(Type type);
        public Type GetType(string name); public Type[] GetTypes(); public Type[] GetExportedTypes(); public AssemblyName GetName(); public IO.Stream GetManifestResourceStream(string name);
    }
    public static class CustomAttributeExtensions
    {
        public static T GetCustomAttribute<T>(this MemberInfo member); public static T GetCustomAttribute<T>(this MemberInfo member, bool inherit); public static T GetCustomAttribute<T>(this ParameterInfo parameter); public static T GetCustomAttribute<T>(this Assembly assembly);
        public static IEnumerable<T> GetCustomAttributes<T>(this MemberInfo member); public static IEnumerable<T> GetCustomAttributes<T>(this MemberInfo member, bool inherit); public static bool IsDefined(this MemberInfo member, Type type);
    }
    public static class IntrospectionExtensions { public static TypeInfo GetTypeInfo(this Type type); }
    public static class RuntimeReflectionExtensions { public static MethodInfo GetMethodInfo(this Delegate value); public static IEnumerable<MethodInfo> GetRuntimeMethods(this Type type); public static MethodInfo GetRuntimeMethod(this Type type, string name, Type[] parameters); public static IEnumerable<PropertyInfo> GetRuntimeProperties(this Type type); public static PropertyInfo GetRuntimeProperty(this Type type, string name); public static IEnumerable<FieldInfo> GetRuntimeFields(this Type type); }
}

namespace System.Threading
{
    public enum LazyThreadSafetyMode { None, PublicationOnly, ExecutionAndPublication }
    public struct CancellationToken
    {
        public static CancellationToken None { get; } public CancellationToken(bool canceled); public bool IsCancellationRequested { get; } public bool CanBeCanceled { get; }
        public void ThrowIfCancellationRequested(); public CancellationTokenRegistration Register(Action callback); public CancellationTokenRegistration Register(Action<object> callback, object state);
    }
    public struct CancellationTokenRegistration : IDisposable { public void Dispose(); }
    public class CancellationTokenSource : IDisposable
    {
        public CancellationTokenSource(); public CancellationTokenSource(TimeSpan delay); public CancellationTokenSource(int delay);
        public CancellationToken Token { get; } public bool IsCancellationRequested { get; } public void Cancel(); public void CancelAfter(TimeSpan delay); public void CancelAfter(int delay); public Tasks.Task CancelAsync(); public void Dispose();
        public static CancellationTokenSource CreateLinkedTokenSource(params CancellationToken[] tokens);
    }
    public class SemaphoreSlim : IDisposable
    {
        public SemaphoreSlim(int initial); public SemaphoreSlim(int initial, int max); public int CurrentCount { get; } public int Release(); public int Release(int count); public void Dispose();
        public void Wait(); public void Wait(CancellationToken token); public bool Wait(TimeSpan timeout); public bool Wait(TimeSpan timeout, CancellationToken token); public bool Wait(int timeout);
        public Tasks.Task WaitAsync(); public Tasks.Task WaitAsync(CancellationToken token); public Tasks.Task<bool> WaitAsync(TimeSpan timeout); public Tasks.Task<bool> WaitAsync(TimeSpan timeout, CancellationToken token); public Tasks.Task<bool> WaitAsync(int timeout);
    }
    public class WaitHandle : IDisposable { public bool WaitOne(); public bool WaitOne(int timeout); public bool WaitOne(TimeSpan timeout); public void Dispose(); }
    public class EventWaitHandle : WaitHandle { public bool Set(); public bool Reset(); }
    public class ManualResetEvent : EventWaitHandle { public ManualResetEvent(bool initial); }
    public class AutoResetEvent : EventWaitHandle { public AutoResetEvent(bool initial); }
    public class ManualResetEventSlim : IDisposable { public ManualResetEventSlim(); public ManualResetEventSlim(bool initial); public bool IsSet { get; } public void Set(); public void Reset(); public void Wait(); public bool Wait(TimeSpan timeout); public void Dispose(); }
    public static class Interlocked
    {
        public static int Increment(ref int value); public static long Increment(ref long value); public static int Decrement(ref int value); public static long Decrement(ref long value); public static int Add(ref int value, int by); public static long Add(ref long value, long by);
        public static T Exchange<T>(ref T target, T value); public static int Exchange(ref int target, int value); public static long Exchange(ref long target, long value); public static long Read(ref long value);
        public static T CompareExchange<T>(ref T target, T value, T comparand); public static int CompareExchange(ref int target, int value, int comparand); public static long CompareExchange(ref long target, long value, long comparand);
    }
    public static class Volatile { public static T Read<T>(ref T target); public static void Write<T>(ref T target, T value); }
    public static class Monitor { public static void Enter(object target); public static void Exit(object target); public static bool TryEnter(object target); public static bool TryEnter(object target, TimeSpan timeout); }
    public class Thread { public Thread(Action start); public static Thread CurrentThread { get; } public int ManagedThreadId { get; } public Globalization.CultureInfo CurrentCulture { get; set; } public static void Sleep(int milliseconds); public static void Sleep(TimeSpan time); public void Start(); public void Join(); }
    public class AsyncLocal<T> { public AsyncLocal(); public T Value { get; set; } }
    public class ThreadLocal<T> { public ThreadLocal(); public ThreadLocal(Func<T> factory); public T Value { get; set; } public void Dispose(); }
    public delegate void TimerCallback(object state);
    public class Timer : IDisposable { public Timer(TimerCallback callback, object state, TimeSpan due, TimeSpan period); public Timer(TimerCallback callback, object state, int due, int period); public void Dispose(); }
}

namespace System.Threading.Tasks
{
    public class Task : IDisposable
    {
        public static Task CompletedTask { get; } public static TaskFactory Factory { get; } public AggregateException Exception { get; } public TaskStatus Status { get; } public int Id { get; }
        public bool IsCompleted { get; } public bool IsCompletedSuccessfully { get; } public bool IsFaulted { get; } public bool IsCanceled { get; }
        public Task(Action action);
        public static Task<T> FromResult<T>(T value); public static Task FromException(Exception error); public static Task<T> FromException<T>(Exception error); public static Task FromCanceled(CancellationToken token); public static Task<T> FromCanceled<T>(CancellationToken token);
        public static Task Delay(int milliseconds); public static Task Delay(TimeSpan time); public static Task Delay(int milliseconds, CancellationToken token); public static Task Delay(TimeSpan time, CancellationToken token);
        public static Task Run(Action action); public static Task Run(Action action, CancellationToken token); public static Task Run(Func<Task> function); public static Task Run(Func<Task> function, CancellationToken token);
        public static Task<T> Run<T>(Func<T> function); public static Task<T> Run<T>(Func<T> function, CancellationToken token); public static Task<T> Run<T>(Func<Task<T>> function); public static Task<T> Run<T>(Func<Task<T>> function, CancellationToken token);
        public static Task WhenAll(params Task[] tasks); public static Task WhenAll(IEnumerable<Task> tasks); public static Task<T[]> WhenAll<T>(params Task<T>[] tasks); public static Task<T[]> WhenAll<T>(IEnumerable<Task<T>> tasks);
        public static Task<Task> WhenAny(params Task[] tasks); public static Task<Task> WhenAny(IEnumerable<Task> tasks); public static Task<Task<T>> WhenAny<T>(params Task<T>[] tasks);
        public static void WaitAll(params Task[] tasks); public static int WaitAny(params Task[] tasks); public static Runtime.CompilerServices.YieldAwaitable Yield();
        public Task ConfigureAwait(bool continueOnCapturedContext); public Runtime.CompilerServices.TaskAwaiter GetAwaiter(); public void Wait(); public bool Wait(TimeSpan timeout); public bool Wait(int timeout); public void Wait(CancellationToken token); public Task WaitAsync(TimeSpan timeout); public Task WaitAsync(CancellationToken token);
        public Task ContinueWith(Action<Task> action); public Task ContinueWith(Action<Task> action, TaskContinuationOptions options); public Task ContinueWith(Action<Task> action, CancellationToken token, TaskContinuationOptions options, TaskScheduler scheduler);
        public Task<R> ContinueWith<R>(Func<Task, R> function); public Task<R> ContinueWith<R>(Func<Task, R> function, TaskContinuationOptions options);
        public void Start(); public void Dispose();
    }
    public class Task<T> : Task
    {
        public Task(Func<T> function); public T Result { get; } public Task<T> ConfigureAwait(bool continueOnCapturedContext); public Runtime.CompilerServices.TaskAwaiter<T> GetAwaiter(); public Task<T> WaitAsync(TimeSpan timeout); public Task<T> WaitAsync(CancellationToken token);
        public Task ContinueWith(Action<Task<T>> action); public Task ContinueWith(Action<Task<T>> action, TaskContinuationOptions options); public Task<R> ContinueWith<R>(Func<Task<T>, R> function); public Task<R> ContinueWith<R>(Func<Task<T>, R> function, TaskContinuationOptions options);
    }
    public struct ValueTask { public static ValueTask CompletedTask { get; } public ValueTask(Task task); public bool IsCompleted { get; } public bool IsCompletedSuccessfully { get; } public ValueTask ConfigureAwait(bool continueOnCapturedContext); public Task AsTask(); public Runtime.CompilerServices.TaskAwaiter GetAwaiter(); public ValueTask Preserve(); public static ValueTask<T> FromResult<T>(T value); }
    public struct ValueTask<T> { public ValueTask(T value); public ValueTask(Task<T> task); public T Result { get; } public bool IsCompleted { get; } public bool IsCompletedSuccessfully { get; } public ValueTask<T> ConfigureAwait(bool continueOnCapturedContext); public Task<T> AsTask(); public Runtime.CompilerServices.TaskAwaiter<T> GetAwaiter(); public ValueTask<T> Preserve(); }
    public enum TaskStatus { Created, WaitingForActivation, WaitingToRun, Running, WaitingForChildrenToComplete, RanToCompletion, Canceled, Faulted }
    public enum TaskContinuationOptions { None, NotOnCanceled, NotOnFaulted, OnlyOnCanceled, OnlyOnFaulted, OnlyOnRanToCompletion, ExecuteSynchronously }
    public enum TaskCreationOptions { None, LongRunning, AttachedToParent, RunContinuationsAsynchronously }
    public class TaskScheduler { public static TaskScheduler Default { get; } public static TaskScheduler Current { get; } }
    public class TaskFactory { public Task StartNew(Action action); public Task StartNew(Action action, CancellationToken token, TaskCreationOptions options, TaskScheduler scheduler); public Task<T> StartNew<T>(Func<T> function); public Task<T> StartNew<T>(Func<T> function, CancellationToken token, TaskCreationOptions options, TaskScheduler scheduler); }
    public class TaskCompletionSource<T> { public TaskCompletionSource(); public TaskCompletionSource(TaskCreationOptions options); public Task<T> Task { get; } public void SetResult(T value); public bool TrySetResult(T value); public void SetException(Exception error); public bool TrySetException(Exception error); public void SetCanceled(); public bool TrySetCanceled(); }
    public class TaskCompletionSource { public TaskCompletionSource(); public TaskCompletionSource(TaskCreationOptions options); public Task Task { get; } public void SetResult(); public bool TrySetResult(); public void SetException(Exception error); public bool TrySetException(Exception error); }
}

namespace System.Runtime.CompilerServices
{
    public struct TaskAwaiter { public bool IsCompleted { get; } public void GetResult(); }
    public struct TaskAwaiter<T> { public bool IsCompleted { get; } public T GetResult(); }
    public struct YieldAwaitable { }
}

namespace System.Collections
{
    public interface IEnumerable { IEnumerator GetEnumerator(); }
    public interface IEnumerator { object Current { get; } bool MoveNext(); void Reset(); }
    public interface ICollection : IEnumerable { int Count { get; } object SyncRoot { get; } void CopyTo(Array array, int index); }
    public interface IList : ICollection { object this[int index] { get; set; } bool IsReadOnly { get; } int Add(object value); bool Contains(object value); int IndexOf(object value); void Remove(object value); void RemoveAt(int index); void Clear(); }
    public interface IDictionary : ICollection { object this[object key] { get; set; } ICollection Keys { get; } ICollection Values { get; } void Add(object key, object value); bool Contains(object key); void Remove(object key); }
    public interface IComparer { int Compare(object a, object b); }
    public struct DictionaryEntry { public object Key { get; } public object Value { get; } }
}

namespace System.Collections.Generic
{
    public interface IEnumerable<out T> : Collections.IEnumerable { IEnumerator<T> GetEnumerator(); }
    public interface IEnumerator<out T> : Collections.IEnumerator, IDisposable { T Current { get; } }
    public interface IAsyncEnumerable<out T> { IAsyncEnumerator<T> GetAsyncEnumerator(Threading.CancellationToken token = default); }
    public interface IAsyncEnumerator<out T> : IAsyncDisposable { T Current { get; } Threading.Tasks.ValueTask<bool> MoveNextAsync(); }
    public interface ICollection<T> : IEnumerable<T> { int Count { get; } bool IsReadOnly { get; } void Add(T item); bool Remove(T item); bool Contains(T item); void Clear(); void CopyTo(T[] array, int index); }
    public interface IList<T> : ICollection<T> { T this[int index] { get; set; } int IndexOf(T item); void Insert(int index, T item); void RemoveAt(int index); }
    public interface ISet<T> : ICollection<T> { bool Add(T item); void UnionWith(IEnumerable<T> other); void ExceptWith(IEnumerable<T> other); void IntersectWith(IEnumerable<T> other); bool SetEquals(IEnumerable<T> other); bool Overlaps(IEnumerable<T> other); bool IsSubsetOf(IEnumerable<T> other); }
    public interface IReadOnlyCollection<out T> : IEnumerable<T> { int Count { get; } }
    public interface IReadOnlyList<out T> : IReadOnlyCollection<T> { T this[int index] { get; } }
    public interface IReadOnlySet<T> : IReadOnlyCollection<T> { bool Contains(T item); }
    public interface IDictionary<K, V> : ICollection<KeyValuePair<K, V>> { V this[K key] { get; set; } ICollection<K> Keys { get; } ICollection<V> Values { get; } bool ContainsKey(K key); void Add(K key, V value); bool Remove(K key); bool TryGetValue(K key, out V value); }
    public interface IReadOnlyDictionary<K, V> : IReadOnlyCollection<KeyValuePair<K, V>> { V this[K key] { get; } IEnumerable<K> Keys { get; } IEnumerable<V> Values { get; } bool ContainsKey(K key); bool TryGetValue(K key, out V value); }
    public interface IComparer<in T> { int Compare(T a, T b); }
    public interface IEqualityComparer<in T> { bool Equals(T a, T b); int GetHashCode(T value); }
    public struct KeyValuePair<K, V> { public KeyValuePair(K key, V value); public K Key { get; } public V Value { get; } public void Deconstruct(out K key, out V value); }
    public class KeyNotFoundException : SystemException { public KeyNotFoundException(); public KeyNotFoundException(string message); }

    public class List<T> : IList<T>, IReadOnlyList<T>, Collections.IList
    {
        public struct Enumerator : IEnumerator<T> { public T Current { get; } }
        public Enumerator GetEnumerator();
        public List(); public List(int capacity); public List(IEnumerable<T> items);
        public int Count { get; } public int Capacity { get; set; } public T this[int index] { get; set; }
        public void Add(T item); public void AddRange(IEnumerable<T> items); public void Insert(int index, T item); public void InsertRange(int index, IEnumerable<T> items);
        public bool Remove(T item); public void RemoveAt(int index); public void RemoveRange(int index, int count); public int RemoveAll(Predicate<T> match); public void Clear();
        public bool Contains(T item); public int IndexOf(T item); public bool Exists(Predicate<T> match); public bool TrueForAll(Predicate<T> match);
        public T Find(Predicate<T> match); public T FindLast(Predicate<T> match); public List<T> FindAll(Predicate<T> match); public int FindIndex(Predicate<T> match);
        public void ForEach(Action<T> action); public void Sort(); public void Sort(Comparison<T> comparison); public void Sort(IComparer<T> comparer); public void Reverse();
        public List<T> GetRange(int index, int count); public T[] ToArray(); public void CopyTo(T[] array); public Collections.ObjectModel.ReadOnlyCollection<T> AsReadOnly(); public List<R> ConvertAll<R>(Converter<T, R> converter);
    }
    public class Dictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V>, Collections.IDictionary
    {
        public struct Enumerator : IEnumerator<KeyValuePair<K, V>> { public KeyValuePair<K, V> Current { get; } }
        public Enumerator GetEnumerator();
        public Dictionary(); public Dictionary(int capacity); public Dictionary(IEqualityComparer<K> comparer); public Dictionary(IDictionary<K, V> items); public Dictionary(IDictionary<K, V> items, IEqualityComparer<K> comparer); public Dictionary(IEnumerable<KeyValuePair<K, V>> items);
        public int Count { get; } public V this[K key] { get; set; } public ICollection<K> Keys { get; } public ICollection<V> Values { get; }
        public bool ContainsKey(K key); public bool ContainsValue(V value); public void Add(K key, V value); public bool TryAdd(K key, V value); public bool Remove(K key); public bool Remove(K key, out V value); public bool TryGetValue(K key, out V value); public void Clear();
    }
    public class SortedDictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V> { public SortedDictionary(); public int Count { get; } public V this[K key] { get; set; } public ICollection<K> Keys { get; } public ICollection<V> Values { get; } public bool ContainsKey(K key); public void Add(K key, V value); public bool Remove(K key); public bool TryGetValue(K key, out V value); }
    public class SortedList<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V> { public SortedList(); public int Count { get; } public V this[K key] { get; set; } public IList<K> Keys { get; } public IList<V> Values { get; } public bool ContainsKey(K key); public void Add(K key, V value); public bool Remove(K key); public bool TryGetValue(K key, out V value); }
    public class HashSet<T> : ISet<T>, IReadOnlyCollection<T> { public HashSet(); public HashSet(IEnumerable<T> items); public HashSet(IEqualityComparer<T> comparer); public HashSet(IEnumerable<T> items, IEqualityComparer<T> comparer); public int Count { get; } public bool Add(T item); public bool Remove(T item); public bool Contains(T item); public void Clear(); public void UnionWith(IEnumerable<T> other); public void ExceptWith(IEnumerable<T> other); public int RemoveWhere(Predicate<T> match); }
    public class SortedSet<T> : ISet<T>, IReadOnlyCollection<T> { public SortedSet(); public SortedSet(IComparer<T> comparer); public SortedSet(IEnumerable<T> items); public int Count { get; } public T Min { get; } public T Max { get; } public bool Add(T item); public bool Remove(T item); public bool Contains(T item); public void Clear(); }
    public class Queue<T> : IReadOnlyCollection<T>, Collections.ICollection { public Queue(); public Queue(IEnumerable<T> items); public int Count { get; } public void Enqueue(T item); public T Dequeue(); public T Peek(); public bool TryDequeue(out T item); public bool TryPeek(out T item); public bool Contains(T item); public void Clear(); public T[] ToArray(); }
    public class Stack<T> : IReadOnlyCollection<T>, Collections.ICollection { public Stack(); public Stack(IEnumerable<T> items); public int Count { get; } public void Push(T item); public T Pop(); public T Peek(); public bool TryPop(out T item); public bool TryPeek(out T item); public bool Contains(T item); public void Clear(); public T[] ToArray(); }
    public class LinkedListNode<T> { public T Value { get; set; } public LinkedListNode<T> Next { get; } public LinkedListNode<T> Previous { get; } public LinkedList<T> List { get; } }
    public class LinkedList<T> : ICollection<T>, IReadOnlyCollection<T> { public LinkedList(); public int Count { get; } public LinkedListNode<T> First { get; } public LinkedListNode<T> Last { get; } public LinkedListNode<T> AddFirst(T value); public LinkedListNode<T> AddLast(T value); public LinkedListNode<T> Find(T value); public void RemoveFirst(); public void RemoveLast(); public bool Remove(T value); public void Clear(); }
    public class Comparer<T> : IComparer<T> { public static Comparer<T> Default { get; } public static Comparer<T> Create(Comparison<T> comparison); public int Compare(T a, T b); }
    public class EqualityComparer<T> : IEqualityComparer<T> { public static EqualityComparer<T> Default { get; } public bool Equals(T a, T b); public int GetHashCode(T value); }
    public class ReferenceEqualityComparer : IEqualityComparer<object> { public static ReferenceEqualityComparer Instance { get; } }
    public static class CollectionExtensions { public static V GetValueOrDefault<K, V>(this IReadOnlyDictionary<K, V> items, K key); public static V GetValueOrDefault<K, V>(this IReadOnlyDictionary<K, V> items, K key, V other); public static bool TryAdd<K, V>(this IDictionary<K, V> items, K key, V value); public static Collections.ObjectModel.ReadOnlyCollection<T> AsReadOnly<T>(this IList<T> items); }
}

namespace System.Collections.ObjectModel
{
    public class Collection<T> : IList<T>, IReadOnlyList<T>, Collections.IList { public Collection(); public Collection(IList<T> items); protected IList<T> Items { get; } public int Count { get; } public T this[int index] { get; set; } public void Add(T item); public void Insert(int index, T item); public bool Remove(T item); public void RemoveAt(int index); public bool Contains(T item); public int IndexOf(T item); public void Clear(); protected virtual void InsertItem(int index, T item); protected virtual void SetItem(int index, T item); protected virtual void RemoveItem(int index); protected virtual void ClearItems(); }
    public class ObservableCollection<T> : Collection<T> { public ObservableCollection(); public ObservableCollection(IEnumerable<T> items); public void Move(int from, int to); }
    public class KeyedCollection<K, T> : Collection<T> { public T this[K key] { get; } public bool Contains(K key); public bool Remove(K key); protected virtual K GetKeyForItem(T item); }
    public class ReadOnlyCollection<T> : IList<T>, IReadOnlyList<T>, Collections.IList { public ReadOnlyCollection(IList<T> items); protected IList<T> Items { get; } public int Count { get; } public T this[int index] { get; } public bool Contains(T item); public int IndexOf(T item); }
    public class ReadOnlyDictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V> { public ReadOnlyDictionary(IDictionary<K, V> items); public int Count { get; } public V this[K key] { get; } public bool ContainsKey(K key); public bool TryGetValue(K key, out V value); }
}

namespace System.Collections.Concurrent
{
    public class ConcurrentDictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V>, Collections.IDictionary
    {
        public ConcurrentDictionary(); public ConcurrentDictionary(IEqualityComparer<K> comparer); public ConcurrentDictionary(IEnumerable<KeyValuePair<K, V>> items); public ConcurrentDictionary(int concurrency, int capacity);
        public int Count { get; } public bool IsEmpty { get; } public V this[K key] { get; set; } public ICollection<K> Keys { get; } public ICollection<V> Values { get; }
        public V GetOrAdd(K key, V value); public V GetOrAdd(K key, Func<K, V> factory); public V GetOrAdd<A>(K key, Func<K, A, V> factory, A argument);
        public V AddOrUpdate(K key, V value, Func<K, V, V> update); public V AddOrUpdate(K key, Func<K, V> add, Func<K, V, V> update);
        public bool TryAdd(K key, V value); public bool TryGetValue(K key, out V value); public bool TryRemove(K key, out V value); public bool TryUpdate(K key, V value, V comparison); public bool ContainsKey(K key); public void Clear(); public KeyValuePair<K, V>[] ToArray();
    }
    public class ConcurrentQueue<T> : IReadOnlyCollection<T>, Collections.ICollection { public ConcurrentQueue(); public ConcurrentQueue(IEnumerable<T> items); public int Count { get; } public bool IsEmpty { get; } public void Enqueue(T item); public bool TryDequeue(out T item); public bool TryPeek(out T item); public T[] ToArray(); }
    public class ConcurrentStack<T> : IReadOnlyCollection<T>, Collections.ICollection { public ConcurrentStack(); public int Count { get; } public bool IsEmpty { get; } public void Push(T item); public bool TryPop(out T item); public bool TryPeek(out T item); }
    public class ConcurrentBag<T> : IReadOnlyCollection<T>, Collections.ICollection { public ConcurrentBag(); public ConcurrentBag(IEnumerable<T> items); public int Count { get; } public bool IsEmpty { get; } public void Add(T item); public bool TryTake(out T item); public bool TryPeek(out T item); }
    public class BlockingCollection<T> : IEnumerable<T> { public BlockingCollection(); public int Count { get; } public void Add(T item); public T Take(); public bool TryTake(out T item); public void CompleteAdding(); public IEnumerable<T> GetConsumingEnumerable(); }
}

namespace System.Linq
{
    public interface IGrouping<out K, out T> : IEnumerable<T> { K Key { get; } }
    public interface ILookup<K, T> : IEnumerable<IGrouping<K, T>> { int Count { get; } IEnumerable<T> this[K key] { get; } bool Contains(K key); }
    public interface IOrderedEnumerable<out T> : IEnumerable<T> { }
    public interface IQueryProvider { IQueryable CreateQuery(Expressions.Expression expression); IQueryable<T> CreateQuery<T>(Expressions.Expression expression); object Execute(Expressions.Expression expression); R Execute<R>(Expressions.Expression expression); }
    public interface IQueryable : Collections.IEnumerable { Type ElementType { get; } Expressions.Expression Expression { get; } IQueryProvider Provider { get; } }
    public interface IQueryable<out T> : IEnumerable<T>, IQueryable { }
    public interface IOrderedQueryable<out T> : IQueryable<T> { }

    public static class Enumerable
    {
        public static IEnumerable<int> Range(int start, int count);
        public static IEnumerable<T> Repeat<T>(T value, int count);
        public static IEnumerable<T> Empty<T>();
        public static IEnumerable<T> AsEnumerable<T>(this IEnumerable<T> items);
        public static IEnumerable<R> Cast<R>(this Collections.IEnumerable items);
        public static IEnumerable<R> OfType<R>(this Collections.IEnumerable items);
        public static IEnumerable<R> Select<T, R>(this IEnumerable<T> items, Func<T, R> selector);
        public static IEnumerable<R> Select<T, R>(this IEnumerable<T> items, Func<T, int, R> selector);
        public static IEnumerable<R> SelectMany<T, R>(this IEnumerable<T> items, Func<T, IEnumerable<R>> selector);
        public static IEnumerable<R> SelectMany<T, R>(this IEnumerable<T> items, Func<T, int, IEnumerable<R>> selector);
        public static IEnumerable<R> SelectMany<T, C, R>(this IEnumerable<T> items, Func<T, IEnumerable<C>> collection, Func<T, C, R> result);
        public static IEnumerable<T> Where<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static IEnumerable<T> Where<T>(this IEnumerable<T> items, Func<T, int, bool> predicate);
        public static T First<T>(this IEnumerable<T> items); public static T First<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static T FirstOrDefault<T>(this IEnumerable<T> items); public static T FirstOrDefault<T>(this IEnumerable<T> items, Func<T, bool> predicate); public static T FirstOrDefault<T>(this IEnumerable<T> items, T other);
        public static T Last<T>(this IEnumerable<T> items); public static T Last<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static T LastOrDefault<T>(this IEnumerable<T> items); public static T LastOrDefault<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static T Single<T>(this IEnumerable<T> items); public static T Single<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static T SingleOrDefault<T>(this IEnumerable<T> items); public static T SingleOrDefault<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static T ElementAt<T>(this IEnumerable<T> items, int index); public static T ElementAtOrDefault<T>(this IEnumerable<T> items, int index);
        public static bool Any<T>(this IEnumerable<T> items); public static bool Any<T>(this IEnumerable<T> items, Func<T, bool> predicate); public static bool All<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static int Count<T>(this IEnumerable<T> items); public static int Count<T>(this IEnumerable<T> items, Func<T, bool> predicate); public static long LongCount<T>(this IEnumerable<T> items);
        public static bool Contains<T>(this IEnumerable<T> items, T value); public static bool Contains<T>(this IEnumerable<T> items, T value, IEqualityComparer<T> comparer);
        public static bool SequenceEqual<T>(this IEnumerable<T> items, IEnumerable<T> other); public static bool SequenceEqual<T>(this IEnumerable<T> items, IEnumerable<T> other, IEqualityComparer<T> comparer);
        public static IOrderedEnumerable<T> OrderBy<T, K>(this IEnumerable<T> items, Func<T, K> key); public static IOrderedEnumerable<T> OrderBy<T, K>(this IEnumerable<T> items, Func<T, K> key, IComparer<K> comparer);
        public static IOrderedEnumerable<T> OrderByDescending<T, K>(this IEnumerable<T> items, Func<T, K> key); public static IOrderedEnumerable<T> OrderByDescending<T, K>(this IEnumerable<T> items, Func<T, K> key, IComparer<K> comparer);
        public static IOrderedEnumerable<T> ThenBy<T, K>(this IOrderedEnumerable<T> items, Func<T, K> key); public static IOrderedEnumerable<T> ThenBy<T, K>(this IOrderedEnumerable<T> items, Func<T, K> key, IComparer<K> comparer); public static IOrderedEnumerable<T> ThenByDescending<T, K>(this IOrderedEnumerable<T> items, Func<T, K> key);
        public static IOrderedEnumerable<T> Order<T>(this IEnumerable<T> items); public static IOrderedEnumerable<T> OrderDescending<T>(this IEnumerable<T> items);
        public static IEnumerable<IGrouping<K, T>> GroupBy<T, K>(this IEnumerable<T> items, Func<T, K> key); public static IEnumerable<IGrouping<K, T>> GroupBy<T, K>(this IEnumerable<T> items, Func<T, K> key, IEqualityComparer<K> comparer);
        public static IEnumerable<IGrouping<K, E>> GroupBy<T, K, E>(this IEnumerable<T> items, Func<T, K> key, Func<T, E> element); public static IEnumerable<R> GroupBy<T, K, R>(this IEnumerable<T> items, Func<T, K> key, Func<K, IEnumerable<T>, R> result);
        public static ILookup<K, T> ToLookup<T, K>(this IEnumerable<T> items, Func<T, K> key); public static ILookup<K, E> ToLookup<T, K, E>(this IEnumerable<T> items, Func<T, K> key, Func<T, E> element);
        public static IEnumerable<R> Join<T, I, K, R>(this IEnumerable<T> outer, IEnumerable<I> inner, Func<T, K> outerKey, Func<I, K> innerKey, Func<T, I, R> result);
        public static IEnumerable<R> GroupJoin<T, I, K, R>(this IEnumerable<T> outer, IEnumerable<I> inner, Func<T, K> outerKey, Func<I, K> innerKey, Func<T, IEnumerable<I>, R> result);
        public static List<T> ToList<T>(this IEnumerable<T> items); public static T[] ToArray<T>(this IEnumerable<T> items); public static HashSet<T> ToHashSet<T>(this IEnumerable<T> items); public static HashSet<T> ToHashSet<T>(this IEnumerable<T> items, IEqualityComparer<T> comparer);
        public static Dictionary<K, V> ToDictionary<K, V>(this IEnumerable<KeyValuePair<K, V>> items); public static Dictionary<K, T> ToDictionary<T, K>(this IEnumerable<T> items, Func<T, K> key); public static Dictionary<K, T> ToDictionary<T, K>(this IEnumerable<T> items, Func<T, K> key, IEqualityComparer<K> comparer);
        public static Dictionary<K, V> ToDictionary<T, K, V>(this IEnumerable<T> items, Func<T, K> key, Func<T, V> element); public static Dictionary<K, V> ToDictionary<T, K, V>(this IEnumerable<T> items, Func<T, K> key, Func<T, V> element, IEqualityComparer<K> comparer);
        public static IEnumerable<T> Concat<T>(this IEnumerable<T> items, IEnumerable<T> other); public static IEnumerable<T> Union<T>(this IEnumerable<T> items, IEnumerable<T> other); public static IEnumerable<T> Except<T>(this IEnumerable<T> items, IEnumerable<T> other); public static IEnumerable<T> Intersect<T>(this IEnumerable<T> items, IEnumerable<T> other);
        public static IEnumerable<T> Distinct<T>(this IEnumerable<T> items); public static IEnumerable<T> Distinct<T>(this IEnumerable<T> items, IEqualityComparer<T> comparer); public static IEnumerable<T> DistinctBy<T, K>(this IEnumerable<T> items, Func<T, K> key);
        public static IEnumerable<T> Skip<T>(this IEnumerable<T> items, int count); public static IEnumerable<T> SkipLast<T>(this IEnumerable<T> items, int count); public static IEnumerable<T> SkipWhile<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static IEnumerable<T> Take<T>(this IEnumerable<T> items, int count); public static IEnumerable<T> TakeLast<T>(this IEnumerable<T> items, int count); public static IEnumerable<T> TakeWhile<T>(this IEnumerable<T> items, Func<T, bool> predicate);
        public static IEnumerable<T> Reverse<T>(this IEnumerable<T> items); public static IEnumerable<T> Append<T>(this IEnumerable<T> items, T value); public static IEnumerable<T> Prepend<T>(this IEnumerable<T> items, T value); public static IEnumerable<T> DefaultIfEmpty<T>(this IEnumerable<T> items); public static IEnumerable<T> DefaultIfEmpty<T>(this IEnumerable<T> items, T value); public static IEnumerable<T[]> Chunk<T>(this IEnumerable<T> items, int size);
        public static IEnumerable<R> Zip<A, B, R>(this IEnumerable<A> items, IEnumerable<B> other, Func<A, B, R> result); public static IEnumerable<(A First, B Second)> Zip<A, B>(this IEnumerable<A> items, IEnumerable<B> other);
        public static T Aggregate<T>(this IEnumerable<T> items, Func<T, T, T> function); public static A Aggregate<T, A>(this IEnumerable<T> items, A seed, Func<A, T, A> function); public static R Aggregate<T, A, R>(this IEnumerable<T> items, A seed, Func<A, T, A> function, Func<A, R> result);
        public static T Max<T>(this IEnumerable<T> items); public static R Max<T, R>(this IEnumerable<T> items, Func<T, R> selector); public static T MaxBy<T, K>(this IEnumerable<T> items, Func<T, K> key);
        public static T Min<T>(this IEnumerable<T> items); public static R Min<T, R>(this IEnumerable<T> items, Func<T, R> selector); public static T MinBy<T, K>(this IEnumerable<T> items, Func<T, K> key);
        public static int Sum(this IEnumerable<int> items); public static long Sum(this IEnumerable<long> items); public static double Sum(this IEnumerable<double> items); public static decimal Sum(this IEnumerable<decimal> items);
        public static int Sum<T>(this IEnumerable<T> items, Func<T, int> selector); public static long Sum<T>(this IEnumerable<T> items, Func<T, long> selector); public static double Sum<T>(this IEnumerable<T> items, Func<T, double> selector); public static decimal Sum<T>(this IEnumerable<T> items, Func<T, decimal> selector);
        public static double Average(this IEnumerable<int> items); public static double Average(this IEnumerable<double> items); public static double Average<T>(this IEnumerable<T> items, Func<T, int> selector); public static double Average<T>(this IEnumerable<T> items, Func<T, double> selector);
    }

    public static class Queryable
    {
        public static IQueryable<T> AsQueryable<T>(this IEnumerable<T> items); public static IQueryable AsQueryable(this Collections.IEnumerable items);
        public static IQueryable<R> Cast<R>(this IQueryable items); public static IQueryable<R> OfType<R>(this IQueryable items);
        public static IQueryable<R> Select<T, R>(this IQueryable<T> items, Expressions.Expression<Func<T, R>> selector); public static IQueryable<R> SelectMany<T, R>(this IQueryable<T> items, Expressions.Expression<Func<T, IEnumerable<R>>> selector);
        public static IQueryable<T> Where<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate);
        public static IOrderedQueryable<T> OrderBy<T, K>(this IQueryable<T> items, Expressions.Expression<Func<T, K>> key); public static IOrderedQueryable<T> OrderByDescending<T, K>(this IQueryable<T> items, Expressions.Expression<Func<T, K>> key);
        public static IOrderedQueryable<T> ThenBy<T, K>(this IOrderedQueryable<T> items, Expressions.Expression<Func<T, K>> key); public static IOrderedQueryable<T> ThenByDescending<T, K>(this IOrderedQueryable<T> items, Expressions.Expression<Func<T, K>> key);
        public static IQueryable<IGrouping<K, T>> GroupBy<T, K>(this IQueryable<T> items, Expressions.Expression<Func<T, K>> key);
        public static IQueryable<T> Skip<T>(this IQueryable<T> items, int count); public static IQueryable<T> Take<T>(this IQueryable<T> items, int count); public static IQueryable<T> Distinct<T>(this IQueryable<T> items); public static IQueryable<T> Concat<T>(this IQueryable<T> items, IEnumerable<T> other); public static IQueryable<T> Union<T>(this IQueryable<T> items, IEnumerable<T> other);
        public static T First<T>(this IQueryable<T> items); public static T First<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate); public static T FirstOrDefault<T>(this IQueryable<T> items); public static T FirstOrDefault<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate);
        public static T Single<T>(this IQueryable<T> items); public static T Single<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate); public static T SingleOrDefault<T>(this IQueryable<T> items); public static T SingleOrDefault<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate);
        public static bool Any<T>(this IQueryable<T> items); public static bool Any<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate); public static bool All<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate); public static int Count<T>(this IQueryable<T> items); public static int Count<T>(this IQueryable<T> items, Expressions.Expression<Func<T, bool>> predicate);
    }
}

namespace System.Linq.Expressions
{
    public enum ExpressionType { Add, AndAlso, ArrayIndex, Assign, Block, Call, Coalesce, Conditional, Constant, Convert, ConvertChecked, Default, Equal, Lambda, MemberAccess, MemberInit, New, Not, OrElse, Parameter, Quote, TypeAs }
    public class Expression
    {
        public virtual ExpressionType NodeType { get; } public virtual Type Type { get; } public virtual bool CanReduce { get; }
        public virtual Expression Reduce(); protected virtual Expression VisitChildren(ExpressionVisitor visitor); protected virtual Expression Accept(ExpressionVisitor visitor);
        public static ParameterExpression Parameter(Type type); public static ParameterExpression Parameter(Type type, string name); public static ParameterExpression Variable(Type type); public static ParameterExpression Variable(Type type, string name);
        public static ConstantExpression Constant(object value); public static ConstantExpression Constant(object value, Type type); public static DefaultExpression Default(Type type); public static DefaultExpression Empty();
        public static MemberExpression Property(Expression target, string name); public static MemberExpression Property(Expression target, Reflection.PropertyInfo property); public static MemberExpression Property(Expression target, Reflection.MethodInfo accessor); public static MemberExpression Property(Expression target, Type type, string name); public static IndexExpression Property(Expression target, string name, params Expression[] arguments); public static IndexExpression Property(Expression target, Reflection.PropertyInfo property, params Expression[] arguments);
        public static MemberExpression Field(Expression target, string name); public static MemberExpression Field(Expression target, Reflection.FieldInfo field); public static MemberExpression PropertyOrField(Expression target, string name); public static MemberExpression MakeMemberAccess(Expression target, Reflection.MemberInfo member);
        public static MethodCallExpression Call(Reflection.MethodInfo method, params Expression[] arguments); public static MethodCallExpression Call(Expression target, Reflection.MethodInfo method); public static MethodCallExpression Call(Expression target, Reflection.MethodInfo method, params Expression[] arguments); public static MethodCallExpression Call(Expression target, Reflection.MethodInfo method, IEnumerable<Expression> arguments); public static MethodCallExpression Call(Type type, string name, Type[] types, params Expression[] arguments); public static MethodCallExpression Call(Expression target, string name, Type[] types, params Expression[] arguments);
        public static LambdaExpression Lambda(Expression body, params ParameterExpression[] parameters); public static LambdaExpression Lambda(Expression body, IEnumerable<ParameterExpression> parameters); public static LambdaExpression Lambda(Type type, Expression body, params ParameterExpression[] parameters); public static LambdaExpression Lambda(Type type, Expression body, IEnumerable<ParameterExpression> parameters);
        public static Expression<T> Lambda<T>(Expression body, params ParameterExpression[] parameters); public static Expression<T> Lambda<T>(Expression body, IEnumerable<ParameterExpression> parameters);
        public static BinaryExpression Assign(Expression left, Expression right); public static BinaryExpression Equal(Expression left, Expression right); public static BinaryExpression NotEqual(Expression left, Expression right); public static BinaryExpression ReferenceEqual(Expression left, Expression right); public static BinaryExpression ReferenceNotEqual(Expression left, Expression right); public static BinaryExpression AndAlso(Expression left, Expression right); public static BinaryExpression OrElse(Expression left, Expression right); public static BinaryExpression And(Expression left, Expression right); public static BinaryExpression Or(Expression left, Expression right); public static BinaryExpression LessThan(Expression left, Expression right); public static BinaryExpression GreaterThan(Expression left, Expression right); public static BinaryExpression Add(Expression left, Expression right); public static BinaryExpression Coalesce(Expression left, Expression right); public static BinaryExpression ArrayIndex(Expression array, Expression index); public static BinaryExpression MakeBinary(ExpressionType kind, Expression left, Expression right);
        public static UnaryExpression Convert(Expression value, Type type); public static UnaryExpression TypeAs(Expression value, Type type); public static UnaryExpression Not(Expression value); public static UnaryExpression Quote(Expression value); public static UnaryExpression Throw(Expression value); public static UnaryExpression Throw(Expression value, Type type); public static UnaryExpression ArrayLength(Expression array); public static UnaryExpression PostIncrementAssign(Expression value); public static UnaryExpression PreIncrementAssign(Expression value); public static TypeBinaryExpression TypeIs(Expression value, Type type);
        public static ConditionalExpression Condition(Expression test, Expression yes, Expression no); public static ConditionalExpression Condition(Expression test, Expression yes, Expression no, Type type); public static ConditionalExpression IfThen(Expression test, Expression yes); public static ConditionalExpression IfThenElse(Expression test, Expression yes, Expression no);
        public static BlockExpression Block(params Expression[] items); public static BlockExpression Block(IEnumerable<Expression> items); public static BlockExpression Block(IEnumerable<ParameterExpression> variables, params Expression[] items); public static BlockExpression Block(IEnumerable<ParameterExpression> variables, IEnumerable<Expression> items); public static BlockExpression Block(Type type, IEnumerable<ParameterExpression> variables, IEnumerable<Expression> items);
        public static NewExpression New(Type type); public static NewExpression New(Reflection.ConstructorInfo constructor); public static NewExpression New(Reflection.ConstructorInfo constructor, params Expression[] arguments); public static NewExpression New(Reflection.ConstructorInfo constructor, IEnumerable<Expression> arguments); public static MemberInitExpression MemberInit(NewExpression value, params MemberBinding[] bindings); public static MemberInitExpression MemberInit(NewExpression value, IEnumerable<MemberBinding> bindings); public static MemberAssignment Bind(Reflection.MemberInfo member, Expression value);
        public static InvocationExpression Invoke(Expression target, params Expression[] arguments); public static NewArrayExpression NewArrayBounds(Type type, params Expression[] bounds); public static NewArrayExpression NewArrayInit(Type type, params Expression[] items); public static NewArrayExpression NewArrayInit(Type type, IEnumerable<Expression> items); public static IndexExpression ArrayAccess(Expression array, params Expression[] indexes);
        public static TryExpression TryCatch(Expression body, params CatchBlock[] handlers); public static TryExpression TryFinally(Expression body, Expression last); public static CatchBlock Catch(Type type, Expression body); public static CatchBlock Catch(ParameterExpression variable, Expression body); public static CatchBlock MakeCatchBlock(Type type, ParameterExpression variable, Expression body, Expression filter);
        public static LoopExpression Loop(Expression body); public static LoopExpression Loop(Expression body, LabelTarget end); public static LabelTarget Label(); public static LabelTarget Label(string name); public static LabelTarget Label(Type type, string name); public static GotoExpression Break(LabelTarget target); public static Type GetDelegateType(params Type[] types); public static Type GetFuncType(params Type[] types);
    }
    public class LambdaExpression : Expression { public Expression Body { get; } public string Name { get; } public Collections.ObjectModel.ReadOnlyCollection<ParameterExpression> Parameters { get; } public Type ReturnType { get; } public Delegate Compile(); }
    public class Expression<T> : LambdaExpression { public T Compile(); public Expression<T> Update(Expression body, IEnumerable<ParameterExpression> parameters); }
    public class ParameterExpression : Expression { public string Name { get; } }
    public class ConstantExpression : Expression { public object Value { get; } }
    public class DefaultExpression : Expression { }
    public class MemberExpression : Expression { public Expression Expression { get; } public Reflection.MemberInfo Member { get; } public MemberExpression Update(Expression target); }
    public class MethodCallExpression : Expression { public Expression Object { get; } public Reflection.MethodInfo Method { get; } public Collections.ObjectModel.ReadOnlyCollection<Expression> Arguments { get; } public MethodCallExpression Update(Expression target, IEnumerable<Expression> arguments); }
    public class BinaryExpression : Expression { public Expression Left { get; } public Expression Right { get; } }
    public class UnaryExpression : Expression { public Expression Operand { get; } }
    public class TypeBinaryExpression : Expression { public Expression Expression { get; } public Type TypeOperand { get; } }
    public class ConditionalExpression : Expression { public Expression Test { get; } public Expression IfTrue { get; } public Expression IfFalse { get; } }
    public class BlockExpression : Expression { public Collections.ObjectModel.ReadOnlyCollection<Expression> Expressions { get; } public Collections.ObjectModel.ReadOnlyCollection<ParameterExpression> Variables { get; } public Expression Result { get; } }
    public class NewExpression : Expression { public Reflection.ConstructorInfo Constructor { get; } public Collections.ObjectModel.ReadOnlyCollection<Expression> Arguments { get; } public Collections.ObjectModel.ReadOnlyCollection<Reflection.MemberInfo> Members { get; } }
    public class MemberBinding { public Reflection.MemberInfo Member { get; } }
    public class MemberAssignment : MemberBinding { public Expression Expression { get; } }
    public class MemberInitExpression : Expression { public NewExpression NewExpression { get; } public Collections.ObjectModel.ReadOnlyCollection<MemberBinding> Bindings { get; } }
    public class InvocationExpression : Expression { public Expression Expression { get; } public Collections.ObjectModel.ReadOnlyCollection<Expression> Arguments { get; } }
    public class IndexExpression : Expression { public Expression Object { get; } }
    public class NewArrayExpression : Expression { public Collections.ObjectModel.ReadOnlyCollection<Expression> Expressions { get; } }
    public class TryExpression : Expression { public Expression Body { get; } }
    public class LoopExpression : Expression { public Expression Body { get; } }
    public class GotoExpression : Expression { }
    public class LabelTarget { public string Name { get; } }
    public class CatchBlock { }
    public class ExpressionVisitor
    {
        public virtual Expression Visit(Expression node); public static Collections.ObjectModel.ReadOnlyCollection<Expression> Visit(Collections.ObjectModel.ReadOnlyCollection<Expression> nodes);
        protected virtual Expression VisitBinary(BinaryExpression node); protected virtual Expression VisitBlock(BlockExpression node); protected virtual Expression VisitConditional(ConditionalExpression node); protected virtual Expression VisitConstant(ConstantExpression node); protected virtual Expression VisitExtension(Expression node); protected virtual Expression VisitInvocation(InvocationExpression node); protected virtual Expression VisitLambda<T>(Expression<T> node); protected virtual Expression VisitMember(MemberExpression node); protected virtual Expression VisitMemberInit(MemberInitExpression node); protected virtual Expression VisitMethodCall(MethodCallExpression node); protected virtual Expression VisitNew(NewExpression node); protected virtual Expression VisitParameter(ParameterExpression node); protected virtual Expression VisitUnary(UnaryExpression node);
    }
}

namespace System.Text
{
    public class StringBuilder
    {
        public StringBuilder(); public StringBuilder(string value); public StringBuilder(int capacity); public int Length { get; set; } public char this[int index] { get; set; }
        public StringBuilder Append(string value); public StringBuilder Append(char value); public StringBuilder Append(char value, int count); public StringBuilder Append(object value); public StringBuilder Append(int value); public StringBuilder AppendLine(); public StringBuilder AppendLine(string value); public StringBuilder AppendFormat(string format, params object[] args); public StringBuilder AppendJoin(string separator, params object[] values);
        public StringBuilder Insert(int index, string value); public StringBuilder Remove(int start, int length); public StringBuilder Replace(string a, string b); public StringBuilder Clear(); public string ToString(int start, int length);
    }
    public class Encoding { public static Encoding UTF8 { get; } public static Encoding ASCII { get; } public static Encoding Unicode { get; } public static Encoding Default { get; } public byte[] GetBytes(string s); public string GetString(byte[] bytes); }
}

namespace System.Text.RegularExpressions
{
    public class Regex { public Regex(string pattern); public Regex(string pattern, RegexOptions options); public bool IsMatch(string input); public Match Match(string input); public MatchCollection Matches(string input); public string Replace(string input, string replacement); public string Replace(string input, MatchEvaluator evaluator); public string[] Split(string input); public static bool IsMatch(string input, string pattern); public static Match Match(string input, string pattern); public static MatchCollection Matches(string input, string pattern); public static string Replace(string input, string pattern, string replacement); public static string Replace(string input, string pattern, MatchEvaluator evaluator); public static string Escape(string s); }
    public enum RegexOptions { None, IgnoreCase, Multiline, ExplicitCapture, Compiled, Singleline, CultureInvariant }
    public delegate string MatchEvaluator(Match match);
    public class Capture { public int Index { get; } public int Length { get; } public string Value { get; } }
    public class Group : Capture { public bool Success { get; } public string Name { get; } }
    public class Match : Group { public GroupCollection Groups { get; } public Match NextMatch(); }
    public class GroupCollection : IEnumerable<Group> { public Group this[int index] { get; } public Group this[string name] { get; } public int Count { get; } }
    public class MatchCollection : IReadOnlyList<Match> { public int Count { get; } public Match this[int index] { get; } }
}

namespace System.Diagnostics
{
    public class Stopwatch { public static readonly long Frequency; public static Stopwatch StartNew(); public static long GetTimestamp(); public static TimeSpan GetElapsedTime(long start); public bool IsRunning { get; } public TimeSpan Elapsed { get; } public long ElapsedMilliseconds { get; } public long ElapsedTicks { get; } public void Start(); public void Stop(); public void Reset(); public void Restart(); }
    public static class Debug { public static void Assert(bool condition); public static void Assert(bool condition, string message); public static void WriteLine(string message); public static void WriteLine(object value); public static void Fail(string message); }
    public class Process : IDisposable { public static Process GetCurrentProcess(); public static Process Start(string file); public int Id { get; } public int ExitCode { get; } public string ProcessName { get; } public void WaitForExit(); public void Kill(); public void Dispose(); }
}

namespace Microsoft.Extensions.DependencyInjection
{
    public class ServiceDescriptor { public Type ServiceType { get; } public Type ImplementationType { get; } public object ImplementationInstance { get; } }
    public interface IServiceCollection : IList<ServiceDescriptor> { }
    public class ServiceCollection : IServiceCollection { public ServiceCollection(); }
    public class ServiceProvider : IServiceProvider, IDisposable, IAsyncDisposable { public object GetService(Type type); }
    public interface IServiceScope : IDisposable { IServiceProvider ServiceProvider { get; } }
    public struct AsyncServiceScope : IServiceScope, IAsyncDisposable { public IServiceProvider ServiceProvider { get; } }
    public interface IServiceScopeFactory { IServiceScope CreateScope(); }
    public static class ServiceProviderServiceExtensions
    {
        public static T GetService<T>(this IServiceProvider provider);
        public static T GetRequiredService<T>(this IServiceProvider provider);
        public static object GetRequiredService(this IServiceProvider provider, Type type);
        public static IEnumerable<T> GetServices<T>(this IServiceProvider provider);
        public static T GetKeyedService<T>(this IServiceProvider provider, object key);
        public static T GetRequiredKeyedService<T>(this IServiceProvider provider, object key);
        public static IServiceScope CreateScope(this IServiceProvider provider);
        public static AsyncServiceScope CreateAsyncScope(this IServiceProvider provider);
        public static AsyncServiceScope CreateAsyncScope(this IServiceScopeFactory factory);
    }
    public static class ServiceCollectionServiceExtensions
    {
        public static ServiceProvider BuildServiceProvider(this IServiceCollection services);
        public static ServiceProvider BuildServiceProvider(this IServiceCollection services, bool validateScopes);
        public static IServiceCollection AddSingleton(this IServiceCollection services, Type service);
        public static IServiceCollection AddSingleton(this IServiceCollection services, Type service, Type implementation);
        public static IServiceCollection AddSingleton(this IServiceCollection services, Type service, Func<IServiceProvider, object> factory);
        public static IServiceCollection AddSingleton<T>(this IServiceCollection services);
        public static IServiceCollection AddSingleton<T>(this IServiceCollection services, Func<IServiceProvider, T> factory);
        public static IServiceCollection AddSingleton<T, I>(this IServiceCollection services);
        public static IServiceCollection AddSingleton<T, I>(this IServiceCollection services, Func<IServiceProvider, I> factory);
        public static IServiceCollection AddScoped(this IServiceCollection services, Type service);
        public static IServiceCollection AddScoped(this IServiceCollection services, Type service, Type implementation);
        public static IServiceCollection AddScoped(this IServiceCollection services, Type service, Func<IServiceProvider, object> factory);
        public static IServiceCollection AddScoped<T>(this IServiceCollection services);
        public static IServiceCollection AddScoped<T>(this IServiceCollection services, Func<IServiceProvider, T> factory);
        public static IServiceCollection AddScoped<T, I>(this IServiceCollection services);
        public static IServiceCollection AddScoped<T, I>(this IServiceCollection services, Func<IServiceProvider, I> factory);
        public static IServiceCollection AddTransient(this IServiceCollection services, Type service);
        public static IServiceCollection AddTransient(this IServiceCollection services, Type service, Type implementation);
        public static IServiceCollection AddTransient(this IServiceCollection services, Type service, Func<IServiceProvider, object> factory);
        public static IServiceCollection AddTransient<T>(this IServiceCollection services);
        public static IServiceCollection AddTransient<T>(this IServiceCollection services, Func<IServiceProvider, T> factory);
        public static IServiceCollection AddTransient<T, I>(this IServiceCollection services);
        public static IServiceCollection AddTransient<T, I>(this IServiceCollection services, Func<IServiceProvider, I> factory);
        public static IServiceCollection AddSingleton<T>(this IServiceCollection services, T instance);
        public static IServiceCollection AddSingleton(this IServiceCollection services, Type service, object instance);
    }
}
