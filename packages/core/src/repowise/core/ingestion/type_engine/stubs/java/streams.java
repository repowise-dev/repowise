package java.util.stream;

import java.util.Collection;
import java.util.Comparator;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.OptionalDouble;
import java.util.OptionalInt;
import java.util.OptionalLong;
import java.util.Set;
import java.util.function.*;

public interface BaseStream<T, S extends BaseStream<T, S>> extends AutoCloseable {
  Iterator<T> iterator();
  S parallel();
  S sequential();
  S onClose(Runnable r);
}
public interface Stream<T> extends BaseStream<T, Stream<T>> {
  static <T> Stream<T> of(T one);
  static <T> Stream<T> of(T... all);
  static <T> Stream<T> empty();
  static <T> Stream<T> ofNullable(T one);
  static <T> Stream<T> concat(Stream<? extends T> a, Stream<? extends T> b);
  static <T> Stream<T> generate(Supplier<? extends T> make);
  static <T> Stream<T> iterate(T first, UnaryOperator<T> next);
  static <T> Stream<T> iterate(T first, Predicate<? super T> more, UnaryOperator<T> next);
  Stream<T> filter(Predicate<? super T> p);
  <R> Stream<R> map(Function<? super T, ? extends R> by);
  IntStream mapToInt(ToIntFunction<? super T> by);
  LongStream mapToLong(ToLongFunction<? super T> by);
  DoubleStream mapToDouble(ToDoubleFunction<? super T> by);
  <R> Stream<R> flatMap(Function<? super T, ? extends Stream<? extends R>> by);
  <R> Stream<R> mapMulti(BiConsumer<? super T, ? super Consumer<R>> by);
  Stream<T> distinct();
  Stream<T> sorted();
  Stream<T> sorted(Comparator<? super T> by);
  Stream<T> peek(Consumer<? super T> each);
  Stream<T> limit(long n);
  Stream<T> skip(long n);
  Stream<T> takeWhile(Predicate<? super T> p);
  Stream<T> dropWhile(Predicate<? super T> p);
  void forEach(Consumer<? super T> each);
  void forEachOrdered(Consumer<? super T> each);
  Object[] toArray();
  <A> A[] toArray(IntFunction<A[]> make);
  T reduce(T first, BinaryOperator<T> both);
  Optional<T> reduce(BinaryOperator<T> both);
  <U> U reduce(U first, BiFunction<U, ? super T, U> each, BinaryOperator<U> both);
  <R, A> R collect(Collector<? super T, A, R> into);
  <R> R collect(Supplier<R> make, BiConsumer<R, ? super T> each, BiConsumer<R, R> both);
  List<T> toList();
  Optional<T> min(Comparator<? super T> by);
  Optional<T> max(Comparator<? super T> by);
  long count();
  boolean anyMatch(Predicate<? super T> p);
  boolean allMatch(Predicate<? super T> p);
  boolean noneMatch(Predicate<? super T> p);
  Optional<T> findFirst();
  Optional<T> findAny();
}
public interface IntStream extends BaseStream<Integer, IntStream> {
  static IntStream range(int from, int to);
  static IntStream rangeClosed(int from, int to);
  static IntStream of(int... all);
  IntStream filter(IntPredicate p);
  IntStream map(IntUnaryOperator by);
  <U> Stream<U> mapToObj(IntFunction<? extends U> by);
  LongStream mapToLong(IntToLongFunction by);
  Stream<Integer> boxed();
  void forEach(IntConsumer each);
  IntStream sorted();
  IntStream limit(long n);
  int[] toArray();
  int sum();
  long count();
  OptionalInt max();
  OptionalInt min();
  OptionalInt findFirst();
  OptionalDouble average();
  int reduce(int first, IntBinaryOperator both);
  boolean anyMatch(IntPredicate p);
  boolean allMatch(IntPredicate p);
  boolean noneMatch(IntPredicate p);
}
public interface LongStream extends BaseStream<Long, LongStream> {
  static LongStream range(long from, long to);
  static LongStream rangeClosed(long from, long to);
  LongStream filter(LongPredicate p);
  LongStream map(LongUnaryOperator by);
  <U> Stream<U> mapToObj(LongFunction<? extends U> by);
  Stream<Long> boxed();
  void forEach(LongConsumer each);
  long[] toArray();
  long sum();
  OptionalLong max();
  OptionalLong min();
}
public interface DoubleStream extends BaseStream<Double, DoubleStream> {
  <U> Stream<U> mapToObj(DoubleFunction<? extends U> by);
  Stream<Double> boxed();
  double[] toArray();
  double sum();
  OptionalDouble max();
  OptionalDouble min();
  OptionalDouble average();
}
public interface Collector<T, A, R> {
  static <T, R> Collector<T, R, R> of(Supplier<R> make, BiConsumer<R, T> each, BinaryOperator<R> both, Object... traits);
}
public final class Collectors {
  public static <T> Collector<T, ?, List<T>> toList();
  public static <T> Collector<T, ?, Set<T>> toSet();
  public static <T> Collector<T, ?, List<T>> toUnmodifiableList();
  public static <T> Collector<T, ?, Set<T>> toUnmodifiableSet();
  public static <T, C extends Collection<T>> Collector<T, ?, C> toCollection(Supplier<C> make);
  public static <T, K, U> Collector<T, ?, Map<K, U>> toMap(Function<? super T, ? extends K> k, Function<? super T, ? extends U> v);
  public static <T, K, U> Collector<T, ?, Map<K, U>> toMap(Function<? super T, ? extends K> k, Function<? super T, ? extends U> v, BinaryOperator<U> both);
  public static <T, K, U, M extends Map<K, U>> Collector<T, ?, M> toMap(Function<? super T, ? extends K> k, Function<? super T, ? extends U> v, BinaryOperator<U> both, Supplier<M> make);
  public static <T, K> Collector<T, ?, Map<K, List<T>>> groupingBy(Function<? super T, ? extends K> by);
  public static <T, K, A, D> Collector<T, ?, Map<K, D>> groupingBy(Function<? super T, ? extends K> by, Collector<? super T, A, D> inner);
  public static <T, K, D, A, M extends Map<K, D>> Collector<T, ?, M> groupingBy(Function<? super T, ? extends K> by, Supplier<M> make, Collector<? super T, A, D> inner);
  public static <T> Collector<T, ?, Map<Boolean, List<T>>> partitioningBy(Predicate<? super T> p);
  public static <T, U, A, R> Collector<T, ?, R> mapping(Function<? super T, ? extends U> by, Collector<? super U, A, R> inner);
  public static <T, A, R, S> Collector<T, A, S> collectingAndThen(Collector<T, A, R> inner, Function<R, S> then);
  public static Collector<CharSequence, ?, String> joining();
  public static Collector<CharSequence, ?, String> joining(CharSequence between);
  public static Collector<CharSequence, ?, String> joining(CharSequence between, CharSequence before, CharSequence after);
  public static <T> Collector<T, ?, Long> counting();
  public static <T> Collector<T, ?, Integer> summingInt(ToIntFunction<? super T> by);
  public static <T> Collector<T, ?, Long> summingLong(ToLongFunction<? super T> by);
}
public final class StreamSupport { public static <T> Stream<T> stream(Object parts, boolean parallel); }
