package java.lang.ref;

public abstract class Reference<T> { public T get(); }
public class WeakReference<T> extends Reference<T> { public WeakReference(T held) {} }
public class SoftReference<T> extends Reference<T> { public SoftReference(T held) {} }
public class PhantomReference<T> extends Reference<T> {}
