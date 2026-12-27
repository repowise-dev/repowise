package javax.lang.model.element;

import java.util.List;
import javax.lang.model.AnnotatedConstruct;
import javax.lang.model.type.TypeMirror;

public interface Name extends CharSequence {}
public interface Element extends AnnotatedConstruct {
  TypeMirror asType();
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
