package java.util.function;

public interface Function<T, R> {
  static <T> Function<T, T> identity();
  R apply(T a);
  default <V> Function<T, V> andThen(Function<? super R, ? extends V> next);
  default <V> Function<V, R> compose(Function<? super V, ? extends T> before);
}
public interface BiFunction<T, U, R> {
  R apply(T a, U b);
  default <V> BiFunction<T, U, V> andThen(Function<? super R, ? extends V> next);
}
public interface UnaryOperator<T> extends Function<T, T> { static <T> UnaryOperator<T> identity(); }
public interface BinaryOperator<T> extends BiFunction<T, T, T> {}
public interface Supplier<T> { T get(); }
public interface Consumer<T> {
  void accept(T a);
  default Consumer<T> andThen(Consumer<? super T> next);
}
public interface BiConsumer<T, U> { void accept(T a, U b); }
public interface Predicate<T> {
  static <T> Predicate<T> not(Predicate<? super T> p);
  boolean test(T a);
  default Predicate<T> and(Predicate<? super T> p);
  default Predicate<T> or(Predicate<? super T> p);
  default Predicate<T> negate();
}
public interface BiPredicate<T, U> { boolean test(T a, U b); }
public interface BooleanSupplier { boolean getAsBoolean(); }
public interface IntSupplier { int getAsInt(); }
public interface LongSupplier { long getAsLong(); }
public interface DoubleSupplier { double getAsDouble(); }
public interface IntConsumer { void accept(int a); }
public interface LongConsumer { void accept(long a); }
public interface DoubleConsumer { void accept(double a); }
public interface IntPredicate { boolean test(int a); }
public interface LongPredicate { boolean test(long a); }
public interface DoublePredicate { boolean test(double a); }
public interface IntFunction<R> { R apply(int a); }
public interface LongFunction<R> { R apply(long a); }
public interface DoubleFunction<R> { R apply(double a); }
public interface ToIntFunction<T> { int applyAsInt(T a); }
public interface ToLongFunction<T> { long applyAsLong(T a); }
public interface ToDoubleFunction<T> { double applyAsDouble(T a); }
public interface ToIntBiFunction<T, U> { int applyAsInt(T a, U b); }
public interface IntUnaryOperator { int applyAsInt(int a); }
public interface IntBinaryOperator { int applyAsInt(int a, int b); }
public interface LongUnaryOperator { long applyAsLong(long a); }
public interface LongBinaryOperator { long applyAsLong(long a, long b); }
public interface IntToLongFunction { long applyAsLong(int a); }
