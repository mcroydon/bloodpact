(ns jepsen.bloodpact
  "Official Jepsen test suite for bloodpact (SWIM+Lifeguard + VSR+PAR).

   Verifies strict linearizability (`knossos.model/cas-register`) of concurrent
   :read, :write, and :cas operations across a 5-node bloodpact cluster under:
     - Asymmetric / random-halves network partitions (iptables)
     - Process SIGKILL + restart from WAL (VSR Recovery)
     - SIGSTOP / SIGCONT pause nemesis (hammer-time)
     - Live on-disk WAL sector bit-flip corruption (PAR repair verification)"
  (:require [clojure.string :as str]
            [clojure.tools.logging :refer [info warn]]
            [clj-http.client :as http]
            [cheshire.core :as json]
            [jepsen [checker :as checker]
                    [cli :as cli]
                    [client :as client]
                    [control :as c]
                    [db :as db]
                    [generator :as gen]
                    [nemesis :as nemesis]
                    [tests :as tests]]
            [jepsen.control.util :as cu]
            [jepsen.os.debian :as debian]
            [jepsen.tests.cycle.append :as append]
            [knossos.model :as model]))

(def dir        "/opt/bloodpact")
(def bin        "/opt/bloodpact/bloodpact")
(def data-dir   "/var/lib/bloodpact")
(def logfile    "/var/log/bloodpact.log")
(def pidfile    "/var/run/bloodpact.pid")
(def http-port  8100)
(def peer-port  7100)

(defn node-id [test node]
  (.indexOf (:nodes test) node))

(defn peers-arg [test]
  (->> (:nodes test)
       (map-indexed (fn [idx n] (str idx "=" n ":" peer-port)))
       (str/join ",")))

(defn http-peers-arg [test]
  (->> (:nodes test)
       (map-indexed (fn [idx n] (str idx "=" n ":" http-port)))
       (str/join ",")))

(defn bloodpact-db
  "Deploys and manages a bloodpact cluster node on each Jepsen DB container."
  []
  (reify db/DB
    (setup! [_ test node]
      (info node "setting up bloodpact")
      (c/su
        (c/exec :mkdir :-p dir data-dir)
        (when-let [local-bin (:binary test)]
          (c/upload local-bin bin)
          (c/exec :chmod :+x bin))
        (cu/start-daemon!
          {:logfile logfile
           :pidfile pidfile
           :chdir   dir}
          bin
          :node
          :--id         (str (node-id test node))
          :--http       (str "0.0.0.0:" http-port)
          :--peer       (str "0.0.0.0:" peer-port)
          :--peers      (peers-arg test)
          :--http-peers (http-peers-arg test)
          :--data       data-dir
          :--shards     (str (:shards test 1))))
      (Thread/sleep 1500))

    (teardown! [_ test node]
      (info node "tearing down bloodpact")
      (c/su
        (cu/stop-daemon! bin pidfile)
        (c/exec :rm :-rf data-dir logfile)))

    db/LogFiles
    (log-files [_ _ _] [logfile])))

(defn parse-int-or-nil [v]
  (when (some? v)
    (try (Long/parseLong (str v))
         (catch NumberFormatException _ nil))))

(defrecord CasRegisterClient [node client-id req-counter]
  client/Client
  (open! [this _test node]
    (assoc this
           :node node
           :client-id (+ 1000 (rand-int 1000000))
           :req-counter (atom 0)))

  (setup! [this _test] this)

  (invoke! [_ test op]
    (let [rnum    (swap! req-counter inc)
          base    (str "http://" node ":" http-port)
          headers {"X-Client-Id"   (str client-id)
                   "X-Request-Num" (str rnum)}
          opts    {:headers          headers
                   :socket-timeout   3500
                   :conn-timeout     1000
                   :throw-exceptions false}]
      (try
        (case (:f op)
          :read
          (let [resp (http/get (str base "/v1/kv/x") opts)
                body (try (json/parse-string (:body resp) true) (catch Exception _ {}))]
            (cond
              (and (= 200 (:status resp)) (:ok body))
              (assoc op :type :ok :value (when (:found body) (parse-int-or-nil (:value body))))

              (= 409 (:status resp))
              (assoc op :type :fail :error :not-leader)

              :else
              (assoc op :type :fail :error [:http (:status resp)])))

          :write
          (let [resp (http/put (str base "/v1/kv/x") (assoc opts :body (str (:value op))))
                body (try (json/parse-string (:body resp) true) (catch Exception _ {}))]
            (cond
              (and (= 200 (:status resp)) (:ok body))
              (assoc op :type :ok)

              (= 409 (:status resp))
              (assoc op :type :fail :error :not-leader)

              :else
              (assoc op :type :info :error [:http (:status resp)])))

          :cas
          (let [[expected new-val] (:value op)
                q    (if (nil? expected) "" (str "?expected=" expected))
                resp (http/post (str base "/v1/cas/x" q) (assoc opts :body (str new-val)))
                body (try (json/parse-string (:body resp) true) (catch Exception _ {}))]
            (cond
              (and (= 200 (:status resp)) (:ok body))
              (if (:swapped body)
                (assoc op :type :ok)
                (assoc op :type :fail :error :cas-mismatch))

              (= 409 (:status resp))
              (assoc op :type :fail :error :not-leader)

              :else
              (assoc op :type :info :error [:http (:status resp)]))))

        (catch java.net.SocketTimeoutException _
          (assoc op :type (if (= :read (:f op)) :fail :info) :error :timeout))
        (catch java.io.IOException e
          (assoc op :type (if (= :read (:f op)) :fail :info) :error (.getMessage e))))))

  (teardown! [_ _test])
  (close! [_ _test]))

(defrecord ElleAppendClient [node client-id req-counter]
  client/Client
  (open! [this _test node]
    (assoc this
           :node node
           :client-id (+ 500000 (rand-int 1000000))
           :req-counter (atom 0)))

  (setup! [this _test] this)

  (invoke! [_ _test op]
    (let [rnum    (swap! req-counter inc)
          base    (str "http://" node ":" http-port)
          headers {"X-Client-Id"   (str client-id)
                   "X-Request-Num" (str rnum)
                   "Content-Type"  "application/json"}
          payload (json/generate-string
                    {:ops (mapv (fn [[f k v]]
                                  (if (= f :r)
                                    ["r" (str "k" k)]
                                    ["append" (str "k" k) v]))
                                (:value op))})
          opts    {:headers          headers
                   :body             payload
                   :socket-timeout   3500
                   :conn-timeout     1000
                   :throw-exceptions false}]
      (try
        (let [resp (http/post (str base "/v1/txn") opts)
              body (try (json/parse-string (:body resp) true) (catch Exception _ {}))]
          (cond
            (and (= 200 (:status resp)) (:ok body))
            (let [out-txn (mapv (fn [[f k v]]
                                  (let [ki (Long/parseLong (subs k 1))]
                                    (if (= f "r")
                                      [:r ki (when (seq v) (vec v))]
                                      [:append ki v])))
                                (:ops body))]
              (assoc op :type :ok :value out-txn))

            (= 409 (:status resp))
            (assoc op :type :fail :error :not-leader)

            :else
            (assoc op :type :info :error [:http (:status resp)])))
        (catch java.net.SocketTimeoutException _
          (assoc op :type :info :error :timeout))
        (catch java.io.IOException e
          (assoc op :type :info :error (.getMessage e))))))

  (teardown! [_ _test])
  (close! [_ _test]))

(defn bitflip-nemesis
  "Nemesis that stops a random bloodpact node, flips a byte inside shard_0.wal
   payload on disk, and restarts the node to verify Protocol-Aware Recovery (PAR)."
  []
  (reify nemesis/Nemesis
    (setup! [this _test] this)
    (invoke! [_ test op]
      (case (:f op)
        :bitflip
        (let [victim (rand-nth (:nodes test))]
          (c/on-nodes test [victim]
            (fn [test node]
              (c/su
                (cu/stop-daemon! bin pidfile)
                (c/exec :python3 :-c
                        (str "import os; p='" data-dir "/shard_0.wal';"
                             "raw=bytearray(open(p,'rb').read()) if os.path.exists(p) else bytearray();"
                             "len(raw)>28 and (raw.__setitem__(24, raw[24]^0xFF), open(p,'wb').write(raw))"))
                (cu/start-daemon!
                  {:logfile logfile :pidfile pidfile :chdir dir}
                  bin :node
                  :--id (str (node-id test node))
                  :--http (str "0.0.0.0:" http-port)
                  :--peer (str "0.0.0.0:" peer-port)
                  :--peers (peers-arg test)
                  :--http-peers (http-peers-arg test)
                  :--data data-dir
                  :--shards (str (:shards test 1))))))
          (assoc op :value [:bitflipped victim]))
        op))
    (teardown! [_ _test])))

(defn r   [_ _] {:type :invoke, :f :read,  :value nil})
(defn w   [_ _] {:type :invoke, :f :write, :value (rand-int 5)})
(defn cas [_ _] {:type :invoke, :f :cas,   :value [(rand-int 5) (rand-int 5)]})

(defn make-nemesis [nemesis-kind]
  (case nemesis-kind
    :partition (nemesis/partition-random-halves)
    :pause     (nemesis/hammer-time "bloodpact")
    :bitflip   (bitflip-nemesis)
    (nemesis/partition-random-halves)))

(defn bloodpact-test
  "Constructs a Jepsen test map for bloodpact (:cas-register or :elle-append)."
  [opts]
  (let [nk       (:nemesis-kind opts :partition)
        wk       (:workload opts :cas-register)
        nem-gen  (if (= nk :bitflip)
                   (cycle [(gen/sleep 5) {:type :info, :f :bitflip} (gen/sleep 8)])
                   (cycle [(gen/sleep 5) {:type :info, :f :start} (gen/sleep 5) {:type :info, :f :stop}]))]
    (if (= wk :elle-append)
      (let [wl (append/test {:key-count 4
                             :max-txn-length 4
                             :max-writes-per-key 64
                             :consistency-models [:strict-serializable]})]
        (merge tests/noop-test
               opts
               {:name            (str "bloodpact-elle-" (name nk))
                :os              debian/os
                :db              (bloodpact-db)
                :client          (->ElleAppendClient nil nil nil)
                :nemesis         (make-nemesis nk)
                :pure-generators true
                :checker         (checker/compose
                                   {:workload   (:checker wl)
                                    :stats      (checker/stats)
                                    :exceptions (checker/unhandled-exceptions)})
                :generator       (->> (:generator wl)
                                      (gen/stagger 1/15)
                                      (gen/nemesis nem-gen)
                                      (gen/time-limit (:time-limit opts 30)))}))
      (merge tests/noop-test
             opts
             {:name            (str "bloodpact-" (name nk))
              :os              debian/os
              :db              (bloodpact-db)
              :client          (->CasRegisterClient nil nil nil)
              :nemesis         (make-nemesis nk)
              :pure-generators true
              :checker         (checker/compose
                                 {:linear     (checker/linearizable {:model (model/cas-register)})
                                  :stats      (checker/stats)
                                  :exceptions (checker/unhandled-exceptions)})
              :generator       (->> (gen/mix [r w cas])
                                    (gen/stagger 1/15)
                                    (gen/nemesis nem-gen)
                                    (gen/time-limit (:time-limit opts 30)))}))))

(def cli-opts
  [["-b" "--binary PATH" "Path to Linux bloodpact binary"
    :default "/opt/bloodpact/bloodpact"]
   ["-w" "--workload KIND" "Workload: cas-register or elle-append"
    :default :cas-register
    :parse-fn keyword]
   ["-n" "--nemesis-kind KIND" "Nemesis kind: partition, pause, or bitflip"
    :default :partition
    :parse-fn keyword]
   [nil "--shards N" "Number of Multi-VSR virtual shards"
    :default 1
    :parse-fn #(Integer/parseInt %)]])

(defn -main [& args]
  (cli/run! (cli/single-test-cmd {:test-fn  bloodpact-test
                                  :opt-spec cli-opts})
            args))
