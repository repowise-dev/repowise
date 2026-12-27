package java.util;

import java.io.Serializable;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Predicate;
import java.util.function.Supplier;
import java.util.function.ToDoubleFunction;
import java.util.function.ToIntFunction;
import java.util.function.ToLongFunction;
import java.util.stream.IntStream;
import java.util.stream.Stream;

public final class Optional<T> {
  public static <T> Optional<T> of(T v);
  public static <T> Optional<T> ofNullable(T v);
  public static <T> Optional<T> empty();
  public T get();
  public boolean isPresent();
  public boolean isEmpty();
  public void ifPresent(Consumer<? super T> then);
  public void ifPresentOrElse(Consumer<? super T> then, Runnable other);
  public Optional<T> filter(Predicate<? super T> p);
  public <U> Optional<U> map(Function<? super T, ? extends U> by);
  public <U> Optional<U> flatMap(Function<? super T, ? extends Optional<? extends U>> by);
  public Optional<T> or(Supplier<? extends Optional<? extends T>> other);
  public T orElse(T other);
  public T orElseGet(Supplier<? extends T> other);
  public T orElseThrow();
  public <X extends Throwable> T orElseThrow(Supplier<? extends X> error);
  public Stream<T> stream();
}
public final class OptionalInt { public int getAsInt(); public boolean isPresent(); public int orElse(int v); }
public final class OptionalLong { public long getAsLong(); public boolean isPresent(); public long orElse(long v); }
public final class OptionalDouble { public double getAsDouble(); public boolean isPresent(); public double orElse(double v); }

public interface Comparator<T> {
  static <T, U extends Comparable<? super U>> Comparator<T> comparing(Function<? super T, ? extends U> by);
  static <T, U> Comparator<T> comparing(Function<? super T, ? extends U> by, Comparator<? super U> order);
  static <T> Comparator<T> comparingInt(ToIntFunction<? super T> by);
  static <T> Comparator<T> comparingLong(ToLongFunction<? super T> by);
  static <T> Comparator<T> comparingDouble(ToDoubleFunction<? super T> by);
  static <T extends Comparable<? super T>> Comparator<T> naturalOrder();
  static <T extends Comparable<? super T>> Comparator<T> reverseOrder();
  static <T> Comparator<T> nullsFirst(Comparator<? super T> order);
  static <T> Comparator<T> nullsLast(Comparator<? super T> order);
  int compare(T a, T b);
  default Comparator<T> reversed();
  default Comparator<T> thenComparing(Comparator<? super T> next);
  default <U extends Comparable<? super U>> Comparator<T> thenComparing(Function<? super T, ? extends U> by);
  default <U> Comparator<T> thenComparing(Function<? super T, ? extends U> by, Comparator<? super U> order);
  default Comparator<T> thenComparingInt(ToIntFunction<? super T> by);
  default Comparator<T> thenComparingLong(ToLongFunction<? super T> by);
}

public class Collections {
  public static <T> List<T> emptyList();
  public static <T> Set<T> emptySet();
  public static <K, V> Map<K, V> emptyMap();
  public static <T> Iterator<T> emptyIterator();
  public static <T> Set<T> singleton(T e);
  public static <T> List<T> singletonList(T e);
  public static <K, V> Map<K, V> singletonMap(K k, V v);
  public static <T> Collection<T> unmodifiableCollection(Collection<? extends T> c);
  public static <T> List<T> unmodifiableList(List<? extends T> c);
  public static <T> Set<T> unmodifiableSet(Set<? extends T> c);
  public static <K, V> Map<K, V> unmodifiableMap(Map<? extends K, ? extends V> m);
  public static <T> List<T> synchronizedList(List<T> c);
  public static <K, V> Map<K, V> synchronizedMap(Map<K, V> m);
  public static <T> void sort(List<T> c);
  public static <T> void sort(List<T> c, Comparator<? super T> by);
  public static <T> boolean addAll(Collection<? super T> c, T... all);
  public static <T> T max(Collection<? extends T> c);
  public static <T> T max(Collection<? extends T> c, Comparator<? super T> by);
  public static <T> T min(Collection<? extends T> c);
  public static <T> T min(Collection<? extends T> c, Comparator<? super T> by);
  public static <T> Comparator<T> reverseOrder();
  public static <T> Comparator<T> reverseOrder(Comparator<T> by);
  public static <T> List<T> nCopies(int n, T e);
  public static <E> Set<E> newSetFromMap(Map<E, Boolean> m);
  public static <T> Enumeration<T> enumeration(Collection<T> c);
}
public class Arrays {
  public static <T> List<T> asList(T... all);
  public static <T> Stream<T> stream(T[] all);
  public static <T> Stream<T> stream(T[] all, int from, int to);
  public static IntStream stream(int[] all);
  public static <T> T[] copyOf(T[] all, int size);
  public static byte[] copyOf(byte[] all, int size);
  public static char[] copyOf(char[] all, int size);
  public static int[] copyOf(int[] all, int size);
  public static long[] copyOf(long[] all, int size);
  public static <T> T[] copyOfRange(T[] all, int from, int to);
  public static byte[] copyOfRange(byte[] all, int from, int to);
  public static char[] copyOfRange(char[] all, int from, int to);
  public static int[] copyOfRange(int[] all, int from, int to);
  public static <T> void sort(T[] all, Comparator<? super T> by);
  public static String toString(boolean[] all);
  public static int hashCode(boolean[] all);
  public static String toString(byte[] all);
  public static int hashCode(byte[] all);
  public static String toString(char[] all);
  public static int hashCode(char[] all);
  public static String toString(short[] all);
  public static int hashCode(short[] all);
  public static String toString(int[] all);
  public static int hashCode(int[] all);
  public static String toString(long[] all);
  public static int hashCode(long[] all);
  public static String toString(float[] all);
  public static int hashCode(float[] all);
  public static String toString(double[] all);
  public static int hashCode(double[] all);
  public static String toString(Object[] all);
  public static int hashCode(Object[] all);
}
public final class Objects {
  public static <T> T requireNonNull(T v);
  public static <T> T requireNonNull(T v, String message);
  public static <T> T requireNonNull(T v, Supplier<String> message);
  public static <T> T requireNonNullElse(T v, T other);
  public static <T> T requireNonNullElseGet(T v, Supplier<? extends T> other);
  public static String toString(Object o);
  public static String toString(Object o, String other);
  public static int hash(Object... all);
  public static int hashCode(Object o);
  public static boolean equals(Object a, Object b);
  public static boolean isNull(Object o);
  public static boolean nonNull(Object o);
}
public class NoSuchElementException extends RuntimeException {}
public class ConcurrentModificationException extends RuntimeException {}
public class MissingResourceException extends RuntimeException {}
public final class Locale implements Cloneable, Serializable {
  public static final Locale ROOT, ENGLISH, US, UK, FRANCE, FRENCH, GERMAN, GERMANY;
  public static Locale getDefault();
  public String getLanguage();
  public String getCountry();
}
public class Date implements Comparable<Date>, Cloneable, Serializable { public Date() {} public Date(long at) {} public long getTime(); public java.time.Instant toInstant(); public int getYear(); public int getMonth(); public int getDate(); public int getHours(); public int getMinutes(); public int getSeconds(); }
public abstract class Calendar implements Comparable<Calendar>, Cloneable, Serializable {
  public static Calendar getInstance();
  public int get(int field);
  public Date getTime();
  public long getTimeInMillis();
  public TimeZone getTimeZone();
}
public class GregorianCalendar extends Calendar {}
public abstract class TimeZone implements Cloneable, Serializable { public static TimeZone getTimeZone(String id); public static TimeZone getDefault(); public String getID(); }
public final class UUID implements Comparable<UUID>, Serializable { public static UUID randomUUID(); public static UUID fromString(String s); }
public class Random implements Serializable { public int nextInt(); public int nextInt(int n); public long nextLong(); public double nextDouble(); public boolean nextBoolean(); }
public class BitSet implements Cloneable, Serializable { public boolean get(int at); public int nextSetBit(int from); public int length(); public int cardinality(); }
public class StringTokenizer implements Enumeration<Object> { public String nextToken(); public boolean hasMoreTokens(); }
public final class StringJoiner { public StringJoiner add(CharSequence s); }
public final class Scanner implements Iterator<String>, java.io.Closeable { public String nextLine(); public boolean hasNextLine(); public String next(); public boolean hasNext(); public int nextInt(); public boolean hasNextInt(); public long nextLong(); public double nextDouble(); public boolean nextBoolean(); }
public final class ServiceLoader<S> implements Iterable<S> { public static <S> ServiceLoader<S> load(Class<S> c); }
public abstract class ResourceBundle { public static ResourceBundle getBundle(String n); public static ResourceBundle getBundle(String n, Locale l); public final String getString(String k); }
public final class Currency implements Serializable { public String getCurrencyCode(); }
public interface EventListener {}
public class EventObject implements Serializable { public Object getSource(); }
