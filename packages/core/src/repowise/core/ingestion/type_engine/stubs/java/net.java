package java.net;

import java.io.InputStream;
import java.io.Serializable;

public final class URL implements Serializable { public URL(String s); public String getHost(); public String getPath(); public String getProtocol(); public String getQuery(); public String toExternalForm(); public URI toURI(); public InputStream openStream(); }
public final class URI implements Comparable<URI>, Serializable { public URI(String s); public static URI create(String s); public String getHost(); public String getPath(); public String getScheme(); public URL toURL(); public String toASCIIString(); }
public class InetAddress implements Serializable { public String getHostAddress(); public String getHostName(); }
public class MalformedURLException extends java.io.IOException {}
public class URISyntaxException extends Exception {}
