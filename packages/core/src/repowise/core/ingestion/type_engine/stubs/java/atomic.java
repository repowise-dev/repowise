package java.util.concurrent.atomic;

import java.util.function.UnaryOperator;

public class AtomicInteger extends Number { public int get(); public int incrementAndGet(); public int getAndIncrement(); public int addAndGet(int n); }
public class AtomicLong extends Number { public long get(); public long incrementAndGet(); public long getAndIncrement(); public long addAndGet(long n); }
public class AtomicBoolean implements java.io.Serializable { public boolean get(); public boolean compareAndSet(boolean a, boolean b); }
public class AtomicReference<V> implements java.io.Serializable { public V get(); public V getAndSet(V v); public V updateAndGet(UnaryOperator<V> by); public boolean compareAndSet(V a, V b); }
