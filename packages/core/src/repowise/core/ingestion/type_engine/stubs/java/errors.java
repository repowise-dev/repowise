package java.lang;

import java.io.Serializable;

public class Throwable implements Serializable {
  public Throwable() {}
  public Throwable(String message) {}
  public Throwable(String message, Throwable cause) {}
  public Throwable(Throwable cause) {}
  public String getMessage();
  public String getLocalizedMessage();
  public Throwable getCause();
  public Throwable initCause(Throwable cause);
  public Throwable[] getSuppressed();
  public StackTraceElement[] getStackTrace();
}
public final class StackTraceElement implements Serializable {
  public String getClassName();
  public String getMethodName();
}
public class Exception extends Throwable {}
public class Error extends Throwable {}
public class RuntimeException extends Exception {}
public class IllegalArgumentException extends RuntimeException {}
public class NumberFormatException extends IllegalArgumentException {}
public class IllegalStateException extends RuntimeException {}
public class UnsupportedOperationException extends RuntimeException {}
public class NullPointerException extends RuntimeException {}
public class ClassCastException extends RuntimeException {}
public class ArithmeticException extends RuntimeException {}
public class SecurityException extends RuntimeException {}
public class IndexOutOfBoundsException extends RuntimeException {}
public class ArrayIndexOutOfBoundsException extends IndexOutOfBoundsException {}
public class StringIndexOutOfBoundsException extends IndexOutOfBoundsException {}
public class CloneNotSupportedException extends Exception {}
public class InterruptedException extends Exception {}
public class ReflectiveOperationException extends Exception {}
public class ClassNotFoundException extends ReflectiveOperationException {}
public class NoSuchMethodException extends ReflectiveOperationException {}
public class NoSuchFieldException extends ReflectiveOperationException {}
public class InstantiationException extends ReflectiveOperationException {}
public class IllegalAccessException extends ReflectiveOperationException {}
public class AssertionError extends Error {}
public class VirtualMachineError extends Error {}
public class OutOfMemoryError extends VirtualMachineError {}
public class StackOverflowError extends VirtualMachineError {}
public class LinkageError extends Error {}
public class ExceptionInInitializerError extends LinkageError { public ExceptionInInitializerError() {} public ExceptionInInitializerError(String message) {} public ExceptionInInitializerError(Throwable cause) {} }
public class NoClassDefFoundError extends LinkageError {}
