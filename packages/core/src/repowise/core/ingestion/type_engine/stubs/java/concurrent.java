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
public abstract class AbstractExecutorService implements ExecutorService {}
public interface ThreadFactory { Thread newThread(Runnable r); }
public interface RejectedExecutionHandler { void rejectedExecution(Runnable r, ThreadPoolExecutor pool); }
public class ThreadPoolExecutor extends AbstractExecutorService { public int getActiveCount(); public int getCorePoolSize(); public int getMaximumPoolSize(); public int getLargestPoolSize(); public int getPoolSize(); public long getTaskCount(); public long getCompletedTaskCount(); public long getKeepAliveTime(TimeUnit u); public boolean allowsCoreThreadTimeOut(); public BlockingQueue<Runnable> getQueue(); public ThreadFactory getThreadFactory(); public RejectedExecutionHandler getRejectedExecutionHandler(); public static class AbortPolicy implements RejectedExecutionHandler {} public static class CallerRunsPolicy implements RejectedExecutionHandler {} public static class DiscardPolicy implements RejectedExecutionHandler {} public static class DiscardOldestPolicy implements RejectedExecutionHandler {} }
public class ScheduledThreadPoolExecutor extends ThreadPoolExecutor implements ScheduledExecutorService {}
public interface RunnableFuture<V> extends Runnable, Future<V> {}
public class FutureTask<V> implements RunnableFuture<V> { public FutureTask(Callable<V> c) {} public FutureTask(Runnable r, V v) {} }
public class Semaphore implements java.io.Serializable { public boolean tryAcquire(); public int availablePermits(); }
public class RejectedExecutionException extends RuntimeException {}
public class CancellationException extends IllegalStateException {}
public class CompletionException extends RuntimeException {}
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
  public ConcurrentHashMap() {}
  public ConcurrentHashMap(int size) {}
  public ConcurrentHashMap(Map<? extends K, ? extends V> m) {}
}
public class ConcurrentSkipListMap<K, V> extends AbstractMap<K, V> implements ConcurrentMap<K, V>, NavigableMap<K, V>, Cloneable, java.io.Serializable {}
public class ConcurrentLinkedQueue<E> extends AbstractQueue<E> implements java.io.Serializable {}
public class ConcurrentLinkedDeque<E> extends AbstractCollection<E> implements Deque<E>, java.io.Serializable {}
public class CopyOnWriteArrayList<E> implements List<E>, RandomAccess, Cloneable, java.io.Serializable {}
public interface BlockingQueue<E> extends Queue<E> { void put(E e); E take(); E poll(long n, TimeUnit u); }
public class LinkedBlockingQueue<E> extends AbstractQueue<E> implements BlockingQueue<E>, java.io.Serializable {}
public class ArrayBlockingQueue<E> extends AbstractQueue<E> implements BlockingQueue<E>, java.io.Serializable {}
public class SynchronousQueue<E> extends AbstractQueue<E> implements BlockingQueue<E>, java.io.Serializable {}
public class PriorityBlockingQueue<E> extends AbstractQueue<E> implements BlockingQueue<E>, java.io.Serializable {}
public class DelayQueue<E extends Delayed> extends AbstractQueue<E> implements BlockingQueue<E> {}
public class CountDownLatch { public void countDown(); public long getCount(); }
public enum TimeUnit { NANOSECONDS, MICROSECONDS, MILLISECONDS, SECONDS, MINUTES, HOURS, DAYS; public long toMillis(long n); public long toSeconds(long n); }
public class ExecutionException extends Exception {}
public class TimeoutException extends Exception {}
