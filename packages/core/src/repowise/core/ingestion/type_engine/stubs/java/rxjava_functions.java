package io.reactivex.rxjava3.functions;

public interface Action { void run(); }
public interface Consumer<T> { void accept(T a); }
public interface BiConsumer<T, U> { void accept(T a, U b); }
public interface Function<T, R> { R apply(T a); }
public interface BiFunction<T, U, R> { R apply(T a, U b); }
public interface Predicate<T> { boolean test(T a); }
public interface Supplier<T> { T get(); }
