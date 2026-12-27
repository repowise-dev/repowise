package java.util.concurrent;

import java.util.*;
import java.util.function.*;

public interface Callable<V> { V call(); }
public interface Executor { void execute(Runnable r); }
public interface Future<V> { V get(); V get(long n, TimeUnit u); boolean cancel(boolean now); boolean isDone(); }
public interface ExecutorService extends Executor, AutoCloseable {
  <T> Future<T> submit(Callable<T> c);
  <T> Future<T> submit(Runnable r, T v);
  Future<?> submit(Runnable r);
  <T> List<Future<T>> invokeAll(Collection<? extends Callable<T>> all);
  void shutdown();
}
public interface Delayed extends Comparable<Delayed> {}
public interface ScheduledFuture<V> extends Delayed, Future<V> {}
public interface ScheduledExecutorService extends ExecutorService {
  ScheduledFuture<?> schedule(Runnable r, long n, TimeUnit u);
  <V> ScheduledFuture<V> schedule(Callable<V> c, long n, TimeUnit u);
}
public class Executors { public static ExecutorService newFixedThreadPool(int n); public static ExecutorService newCachedThreadPool(); public static ExecutorService newSingleThreadExecutor(); }
public interface CompletionStage<T> {}
public class CompletableFuture<T> implements Future<T>, CompletionStage<T> {
  public static <U> CompletableFuture<U> supplyAsync(Supplier<U> s);
  public static <U> CompletableFuture<U> completedFuture(U v);
  public static CompletableFuture<Void> runAsync(Runnable r);
  public <U> CompletableFuture<U> thenApply(Function<? super T, ? extends U> by);
  public CompletableFuture<Void> thenAccept(Consumer<? super T> each);
  public <U> CompletableFuture<U> thenCompose(Function<? super T, ? extends CompletionStage<U>> by);
  public boolean complete(T v);
  public T join();
}
public interface ConcurrentMap<K, V> extends Map<K, V> {}
public class ConcurrentHashMap<K, V> extends AbstractMap<K, V> implements ConcurrentMap<K, V>, java.io.Serializable {
  public ConcurrentHashMap();
  public ConcurrentHashMap(int size);
  public ConcurrentHashMap(Map<? extends K, ? extends V> m);
}
public class ConcurrentSkipListMap<K, V> extends AbstractMap<K, V> implements ConcurrentMap<K, V>, NavigableMap<K, V> {}
public class ConcurrentLinkedQueue<E> extends AbstractQueue<E> {}
public class ConcurrentLinkedDeque<E> extends AbstractCollection<E> implements Deque<E> {}
public class CopyOnWriteArrayList<E> implements List<E>, RandomAccess {}
public interface BlockingQueue<E> extends Queue<E> { void put(E e); E take(); E poll(long n, TimeUnit u); }
public class LinkedBlockingQueue<E> extends AbstractQueue<E> implements BlockingQueue<E> {}
public class CountDownLatch { public void countDown(); public long getCount(); }
public enum TimeUnit { NANOSECONDS, MICROSECONDS, MILLISECONDS, SECONDS, MINUTES, HOURS, DAYS; public long toMillis(long n); public long toSeconds(long n); }
public class ExecutionException extends Exception {}
public class TimeoutException extends Exception {}
