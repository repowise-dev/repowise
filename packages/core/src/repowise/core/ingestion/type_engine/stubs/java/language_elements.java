package javax.lang.model.element;

import java.util.List;
import java.util.Set;
import javax.lang.model.AnnotatedConstruct;
import javax.lang.model.type.TypeMirror;

public interface Name extends CharSequence {}
public interface Element extends AnnotatedConstruct {
  TypeMirror asType();
  ElementKind getKind();
  Set<Modifier> getModifiers();
  Name getSimpleName();
  Element getEnclosingElement();
  List<? extends Element> getEnclosedElements();
}
public interface QualifiedNameable extends Element { Name getQualifiedName(); }
public interface PackageElement extends QualifiedNameable {}
public interface TypeElement extends QualifiedNameable { TypeMirror getSuperclass(); List<? extends TypeMirror> getInterfaces(); }
public interface VariableElement extends Element { Object getConstantValue(); }
public interface TypeParameterElement extends Element { List<? extends TypeMirror> getBounds(); }
public interface ExecutableElement extends Element { TypeMirror getReturnType(); List<? extends VariableElement> getParameters(); }
public interface AnnotationMirror { javax.lang.model.type.DeclaredType getAnnotationType(); }
public interface AnnotationValue { Object getValue(); }
public enum Modifier { PUBLIC, PROTECTED, PRIVATE, ABSTRACT, DEFAULT, STATIC, SEALED, NON_SEALED, FINAL, TRANSIENT, VOLATILE, SYNCHRONIZED, NATIVE, STRICTFP }
public enum ElementKind {
  PACKAGE, ENUM, CLASS, ANNOTATION_TYPE, INTERFACE, ENUM_CONSTANT, FIELD, PARAMETER, LOCAL_VARIABLE, EXCEPTION_PARAMETER, METHOD, CONSTRUCTOR,
  STATIC_INIT, INSTANCE_INIT, TYPE_PARAMETER, OTHER, RESOURCE_VARIABLE, MODULE, RECORD, RECORD_COMPONENT, BINDING_VARIABLE;
  public boolean isClass();
  public boolean isInterface();
  public boolean isField();
}
