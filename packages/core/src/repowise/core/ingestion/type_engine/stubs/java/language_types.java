package javax.lang.model.type;

import javax.lang.model.AnnotatedConstruct;

public interface TypeMirror extends AnnotatedConstruct {}
public interface PrimitiveType extends TypeMirror {}
public interface NullType extends ReferenceType {}
public interface NoType extends TypeMirror {}
public interface ReferenceType extends TypeMirror {}
public interface ArrayType extends ReferenceType { TypeMirror getComponentType(); }
public interface DeclaredType extends ReferenceType { javax.lang.model.element.Element asElement(); }
public interface ErrorType extends DeclaredType {}
public interface TypeVariable extends ReferenceType { javax.lang.model.element.Element asElement(); }
public interface WildcardType extends TypeMirror { TypeMirror getExtendsBound(); TypeMirror getSuperBound(); }
public interface ExecutableType extends TypeMirror {}
