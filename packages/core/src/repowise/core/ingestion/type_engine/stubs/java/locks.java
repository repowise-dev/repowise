package java.util.concurrent.locks;

import java.io.Serializable;

public interface Lock { boolean tryLock(); Condition newCondition(); }
public interface Condition {}
public interface ReadWriteLock { Lock readLock(); Lock writeLock(); }
public class ReentrantLock implements Lock, Serializable { public boolean isLocked(); public boolean isHeldByCurrentThread(); }
public class ReentrantReadWriteLock implements ReadWriteLock, Serializable { public ReadLock readLock(); public WriteLock writeLock(); public static class ReadLock implements Lock, Serializable {} public static class WriteLock implements Lock, Serializable {} }
