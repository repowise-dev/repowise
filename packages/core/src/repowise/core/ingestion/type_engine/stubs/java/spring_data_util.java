package org.springframework.data.util;

import java.util.List;
import java.util.Set;
import java.util.function.Function;
import java.util.function.Predicate;
import java.util.function.Supplier;
import java.util.stream.Stream;

public interface Streamable<T> extends Iterable<T>, Supplier<Stream<T>> {
  static <T> Streamable<T> empty();
  static <T> Streamable<T> of(T... all);
  static <T> Streamable<T> of(Iterable<T> all);
  static <T> Streamable<T> of(Supplier<? extends Stream<T>> all);
  default Stream<T> stream();
  default <R> Streamable<R> map(Function<? super T, ? extends R> by);
  default <R> Streamable<R> flatMap(Function<? super T, ? extends Stream<? extends R>> by);
  default Streamable<T> filter(Predicate<? super T> by);
  default boolean isEmpty();
  default Streamable<T> and(Supplier<? extends Stream<? extends T>> more);
  default Streamable<T> and(T... more);
  default Streamable<T> and(Iterable<? extends T> more);
  default Streamable<T> and(Streamable<? extends T> more);
  default List<T> toList();
  default Set<T> toSet();
  default Stream<T> get();
}
