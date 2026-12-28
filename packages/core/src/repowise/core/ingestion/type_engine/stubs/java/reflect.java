package java.lang.reflect;

import java.lang.annotation.Annotation;

public interface Type { default String getTypeName(); }
public interface AnnotatedElement {
  <A extends Annotation> A getAnnotation(Class<A> c);
  boolean isAnnotationPresent(Class<? extends Annotation> c);
  Annotation[] getAnnotations();
}
public interface GenericDeclaration extends AnnotatedElement {}
public interface Member { String getName(); int getModifiers(); Class<?> getDeclaringClass(); }
public interface ParameterizedType extends Type { Type[] getActualTypeArguments(); Type getRawType(); Type getOwnerType(); }
public interface GenericArrayType extends Type { Type getGenericComponentType(); }
public interface WildcardType extends Type { Type[] getUpperBounds(); Type[] getLowerBounds(); }
public interface TypeVariable<D extends GenericDeclaration> extends Type, AnnotatedElement { Type[] getBounds(); D getGenericDeclaration(); String getName(); }
public class AccessibleObject implements AnnotatedElement { public void setAccessible(boolean on); }
public final class Field extends AccessibleObject implements Member { public Object get(Object o); public Class<?> getType(); public Type getGenericType(); }
public abstract class Executable extends AccessibleObject implements Member, GenericDeclaration {
  public Class<?>[] getParameterTypes();
  public Type[] getGenericParameterTypes();
  public Parameter[] getParameters();
}
public final class Method extends Executable { public Object invoke(Object on, Object... args); public Class<?> getReturnType(); public Type getGenericReturnType(); }
public final class Constructor<T> extends Executable { public T newInstance(Object... args); }
public final class Parameter implements AnnotatedElement { public String getName(); public Class<?> getType(); }
public class InvocationTargetException extends ReflectiveOperationException { public Throwable getTargetException(); }
public interface InvocationHandler { Object invoke(Object on, Method m, Object[] args); }
public class Array { public static Object get(Object a, int at); public static int getLength(Object a); public static Object newInstance(Class<?> c, int n); }
public class Modifier {}
