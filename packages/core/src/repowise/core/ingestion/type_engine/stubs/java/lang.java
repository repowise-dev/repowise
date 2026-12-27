package java.lang;

import java.io.Serializable;
import java.lang.reflect.GenericDeclaration;
import java.lang.reflect.Type;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.Iterator;
import java.util.function.Consumer;

public class Object {
  public boolean equals(Object o);
  public int hashCode();
  public String toString();
  protected Object clone();
}

public interface Cloneable {}
public interface AutoCloseable { void close(); }
public interface Runnable { void run(); }
public interface Comparable<T> { int compareTo(T o); }
public interface Appendable { Appendable append(CharSequence s); }
public interface Iterable<T> {
  Iterator<T> iterator();
  default void forEach(Consumer<? super T> each);
}

public interface CharSequence {
  int length();
  char charAt(int at);
  CharSequence subSequence(int from, int to);
}

public class Enum<E extends Enum<E>> implements Comparable<E>, Serializable {
  public String name();
  public int ordinal();
  public Class<E> getDeclaringClass();
}
public class Record {}

public final class Class<T> implements Serializable, GenericDeclaration, Type {
  public static Class<?> forName(String name);
  public Constructor<T> getDeclaredConstructor(Class<?>... params);
  public Constructor<T> getConstructor(Class<?>... params);
  public Method getMethod(String name, Class<?>... params);
  public Method getDeclaredMethod(String name, Class<?>... params);
  public Method[] getMethods();
  public Method[] getDeclaredMethods();
  public Field getField(String name);
  public Field getDeclaredField(String name);
  public Field[] getDeclaredFields();
  public Type getGenericSuperclass();
  public String getName();
  public String getSimpleName();
  public T cast(Object o);
  public T[] getEnumConstants();
  public T newInstance();
  public ClassLoader getClassLoader();
  public Class<?> getComponentType();
  public Class<?> getEnclosingClass();
  public Class<? super T> getSuperclass();
  public boolean isInstance(Object o);
}
public class ClassLoader { public Class<?> loadClass(String name); }
public interface Readable {}
public class Thread implements Runnable {
  public static Thread currentThread();
  public void run();
  public String getName();
  public ClassLoader getContextClassLoader();
}
public class ThreadLocal<T> {
  public T get();
}
