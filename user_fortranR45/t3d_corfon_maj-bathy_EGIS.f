
!                       *****************
                        SUBROUTINE T3D_CORFON
!                       *****************
!
     &(SZF, ST1, ST2, ZF, T1, T2, X, Y, PRIVE, NPOIN2,
     & LISFON, MSK, MASKEL, MATR2D, MESH2D, S)
!
!***********************************************************************
! TELEMAC 3D VERSION 5.1    25/11/97      J.M. JANIN  (LNH) 30 87 72 84
! FORTRAN95 VERSION         MARCH 1999        JACEK A. JANKOWSKI PINXIT
!***********************************************************************
!
! Limitation à +2mNGF de l'altimétrie en Gironde et actualisation de la 
! bathymétrie selon contenu du fichier formaté 1 ('FORMATTED DATA FILE 1').
! Ce fichier contient seulement un 0 si pas de nouvelle bathy.
! Si une nouvelle bathy est disponible, ce fichier est constitué ainsi:
! 
! NPOINB
! XB(1) XB(1) HB(1)
! XB(2) XB(2) HB(2)
! ...
! XB(NPOINB) XB(NPOINB) HB(NPOINB)
!
! où XB,YB sont les coordonnées Lambert93 de chaque point levé, et HB (>0)  
! est par défaut la hauteur d'eau au zéro étiage (fichier brut pour la 
! commission des seuils).
!
!!***********************************************************************
!  FONCTION  : CORRECTION DES FONDS RELEVES POUR TELEMAC-3D
!              (EQUIVALENT A CORFON DANS BIEF MAIS AVEC
!               DISTINCTION ENTRE DONNEES ET STRUCTURES)
!
!              EN STANDARD, CE SOUS-PROGRAMME UTILITAIRE NE FAIT
!              QUE DE LISSER LES FONDS AU PRORATA DU NOMBRE DE
!              LISSAGES FIXE DANS LE FICHIER DES PARAMETRES.
!
!              IL EST A LA DISPOSITION DES UTILISATEURS, POUR
!              LISSER SELECTIVEMENT OU CORRIGER DES FONDS SAISIS
!              PAR EXEMPLE.
!
!-----------------------------------------------------------------------
!
!  FUNCTION  : IMPLEMENTATION OF A NEW BOTTOM ELEVATION
!
!              STANDARD ACTION: SMOOTHING THE BOTTOM ELEVATION
!              (KEY-WORD:  'NUMBER OF BOTTOM SMOOTHINGS'
!                          'NOMBRE DE LISSAGES DU FOND' )
!
!-----------------------------------------------------------------------
!                             ARGUMENTS
! .________________.____.______________________________________________.
! !  NOM           !MODE!                  ROLE                        !
! !________________!____!______________________________________________!
! !  (S)ZF         !<-->! BOTTOM.(IF SZF: STRUCTURE)
! !  (S)T1,2       !<-->! WORK ARRAYS (ST1, ST2 THEIR STRUCTURES
! !  X,Y           ! -->! MESH COORDINATES
! !  PRIVE         ! -->! BLOCK OF PRIVATE ARRAYS
! !  NPOIN2        ! -->! NUMBER OF 2D POINTS
! !  LISFON        ! -->! NUMBER OF SMOOTHINGS REQUIRED
! !  MSK           ! -->! IF YES, THERE ARE MASKED ELEMENTS
! !  MASKEL        ! -->! MASK OF ELEMENTS
! !  MATR          !<-->! WORK MATRIX
! !  IMESH2        ! -->! BLOCK OF INTEGER ARRAYS
! !  AMESH2        ! -->! BLOCK OF DOUBLE PRECISION ARRAYS
! !________________!____!______________________________________________!
! MODE : -->(DONNEE NON MODIFIEE), <--(RESULTAT), <-->(DONNEE MODIFIEE)
!-----------------------------------------------------------------------
!
! SOUS-PROGRAMME APPELE PAR : MITRID
! SOUS-PROGRAMMES APPELES : FILTER
!
!***********************************************************************
!
      USE BIEF
	  USE DECLARATIONS_SPECIAL
	  USE DECLARATIONS_TELEMAC3D, ONLY : T3D_FILES,T3DFO1

      IMPLICIT NONE     
!
!***********************************************************************
!
      INTEGER, INTENT(IN) :: NPOIN2, LISFON
      LOGICAL, INTENT(IN) :: MSK
      TYPE (BIEF_OBJ), INTENT(INOUT) :: SZF, ST1, ST2
      DOUBLE PRECISION, DIMENSION(NPOIN2), INTENT(INOUT) :: ZF, T1, T2 
      DOUBLE PRECISION, DIMENSION(NPOIN2), INTENT(IN) :: X,Y 
      TYPE (BIEF_OBJ),  INTENT(INOUT) :: PRIVE 
      TYPE (BIEF_OBJ),  INTENT(IN)    :: MASKEL
      TYPE (BIEF_OBJ),  INTENT(INOUT) :: MATR2D
      TYPE (BIEF_MESH), INTENT(INOUT) :: MESH2D
      TYPE (BIEF_OBJ),  INTENT(IN)    :: S
!
!------------------------------------------------------------------
!      
      LOGICAL MAS
!
!***********************************************************************
! Ajouts CEREMA/EGIS

      INTEGER I,J,N,K,NPOINB,NFO1,JJ,INUM
      DOUBLE PRECISION, ALLOCATABLE :: X2(:),Y2(:)
      DOUBLE PRECISION, ALLOCATABLE :: BATHYZ(:),BATHY2(:)
      DOUBLE PRECISION DIST1,DIST2,DIST3,DIST4
      DOUBLE PRECISION ZCADR1,ZCADR2,ZCADR3,ZCADR4
      DOUBLE PRECISION DIFX,DIFY,DIST,DISTS,DISTP
      DOUBLE PRECISION ZNUM,ZDEN,ZSAVE      
      DOUBLE PRECISION X2I,Y2I,BATHY2I,DZ      
      LOGICAL OK1,OK2,OK3,OK4,OK
	  CHARACTER(len=60) NOMFICH
!
!***********************************************************************	  
!
!     SMOOTHING THE BOTTOM ELEVATION
!
      IF(LISFON.GT.0) THEN
!
         MAS = .TRUE.
!
         CALL FILTER(SZF,MAS,ST1,ST2,MATR2D,'MATMAS          ',
     &               1.D0,S,S,S,S,S,S,MESH2D,MSK,MASKEL,LISFON)

      ENDIF
!	  
!*** Modification bathy locale *****************************************
!	  
	  DO I=1,NPOIN2
!		  if (ZF(I).ge.3.d0) ZF(I)=3.d0
        IF(Y(I).GT.6448000) THEN
          if (zf(I).ge.2.d0) zf(I)=2.d0
        ENDIF
      ENDDO
!	  
!*** Màj auto bathymétrie **********************************************
!
      ! Unité logique et nom du fichier de bathy
      NFO1=T3D_FILES(T3DFO1)%LU	
      NOMFICH=T3D_FILES(T3DFO1)%NAME
	  
	  ! Lecture du fichier et traitement le cas échéant
	  REWIND(NFO1)
	  READ(NFO1,*) NPOINB
	  IF (NPOINB.GT.0) THEN
	    !
	    WRITE(LU,*) 'MISE A JOUR BATHY : OUI'
		WRITE(LU,*) ' '
		WRITE(LU,*) 'NOMBRE DE LEVES A TRAITER : ',NPOINB
		WRITE(LU,*) ' '
		!
		! Allocation dynamique
		ALLOCATE(X2(NPOINB),Y2(NPOINB),BATHY2(NPOINB),BATHYZ(NPOINB))		
		!
		! Lecture bathy et conversion en mNGF selon PK (~y ici)	  
		! => cette approche n'est valide que pour deslevés dans le chenal!
        DO I=1,NPOINB
	      !print *, I
          READ(NFO1,*) X2I,Y2I,BATHY2I
          !print *, I, X2I,Y2I,BATHY2I
          X2(I) = X2I
          Y2(I) = Y2I
          BATHY2(I) = -BATHY2I
		  !
          ! Conversion ZH > IGN
          IF (Y2I.GT.6501999) THEN
            DZ = 2.871
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6490286.AND.Y2I.LE.6501999) THEN
            DZ = 2.871-(6501999-Y2I)*(2.871-2.859)/(6501999-6490286)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6478169.AND.Y2I.LE.6490286) THEN
            DZ = 2.859-(6490286-Y2I)*(2.859-2.817)/(6490286-6478169)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6464559.AND.Y2I.LE.6478169) THEN
            DZ = 2.817-(6478169-Y2I)*(2.817-2.539)/(6478169-6464559)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6452805.AND.Y2I.LE.6464559) THEN
            DZ = 2.539-(6464559-Y2I)*(2.539-2.296)/(6464559-6452805)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6450445.AND.Y2I.LE.6452805) THEN
            DZ = 2.296-(6452805-Y2I)*(2.296-2.218)/(6452805-6450445)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6445438.AND.Y2I.LE.6450445) THEN
            DZ = 2.218-(6450445-Y2I)*(2.218-2.002)/(6450445-6445438)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6439630.AND.Y2I.LE.6445438) THEN
            DZ = 2.002-(6445438-Y2I)*(2.002-1.878)/(6445438-6439630)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6428749.AND.Y2I.LE.6439630) THEN
            DZ = 1.878-(6439630-Y2I)*(1.878-1.824)/(6439630-6428749)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.GT.6423089.AND.Y2I.LE.6428749) THEN
            DZ = 1.824-(6428749-Y2I)*(1.824-1.812)/(6428749-6423089)
            BATHYZ(I) = BATHY2(I)-DZ
          ELSEIF (Y2I.LE.6423089) THEN
            DZ = 1.812
            BATHYZ(I) = BATHY2(I)-DZ
          ENDIF
        ENDDO
        !
		! Boucle sur les noeuds du maillage
		DO 100 J=1,NPOIN2
	      !
	      !print *, 'avancement' ,100.*J/NPOIN2
		  DISTS=100000.
		  !
		  ! Recherche de la distance au plus proche voisin
		  DO JJ=1,NPOIN2
			if (JJ.NE.J) then
			  DIFX = X(JJ)-X(J)
              DIFY = Y(JJ)-Y(J)
              DISTP = DIFX*DIFX + DIFY*DIFY              		
			  if (distp.lt.dists) then
			    dists=distp
			  endif
			endif
	      ENDDO

          !if the bathymetry data is further than the grid size: we do not change 
          ! Initialisation de la recherche par cadrants
		  ! Attention, les distances sont en réalité des distances au carré !
		  DIST1 = DISTS
          DIST2 = DISTS
          DIST3 = DISTS
          DIST4 = DISTS
          OK1 = .FALSE.
          OK2 = .FALSE.
          OK3 = .FALSE.
          OK4 = .FALSE.
          ZCADR1 = 0.
          ZCADR2 = 0.
          ZCADR3 = 0.
          ZCADR4 = 0.        
		  !
          ! Boucle sur les levés bathy
          DO 30 N=1,NPOINB
            DIFX = X2(N)-X(J)
            DIFY = Y2(N)-Y(J)
            DIST = DIFX*DIFX + DIFY*DIFY
            IF (DIST.LT.1.E-6) DIST=1.E-6
			! Recherche dans chaque cadrant (NE, NO, SO, SE)
            IF (DIFX.LE.0.AND.DIFY.LE.0.) THEN            		
              IF (DIST.LE.DIST1) THEN
                DIST1 = DIST
                ZCADR1 = BATHYZ(N)
                OK1 = .TRUE.
              ENDIF
            ELSEIF(DIFX.GE.0.AND.DIFY.LE.0.) THEN
              IF (DIST.LE.DIST2) THEN
                DIST2 = DIST
                ZCADR2 = BATHYZ(N)
                OK2 = .TRUE.
              ENDIF
            ELSEIF(DIFX.GE.0.AND.DIFY.GE.0.) THEN
              IF (DIST.LE.DIST3) THEN
                DIST3 = DIST
                ZCADR3 = BATHYZ(N)
                OK3 = .TRUE.
              ENDIF
            ELSEIF(DIFX.LE.0.AND.DIFY.GE.0.) THEN
              IF (DIST.LE.DIST4) THEN
                DIST4 = DIST
                ZCADR4 = BATHYZ(N)
                OK4 = .TRUE.
              ENDIF
            ENDIF
30        CONTINUE

          ! Fin de la boucle sur les points bathy
          ZNUM = 0.
          ZDEN = 0.
          INUM = 0.
          IF(OK1) THEN
           ZNUM = ZNUM + ZCADR1/DIST1
           ZDEN = ZDEN + 1./DIST1
           INUM = INUM + 1
          ENDIF
          IF(OK2) THEN
           ZNUM = ZNUM + ZCADR2/DIST2
           ZDEN = ZDEN + 1./DIST2
           INUM = INUM + 1
          ENDIF
          IF(OK3) THEN
           ZNUM = ZNUM + ZCADR3/DIST3
           ZDEN = ZDEN + 1./DIST3
           INUM = INUM + 1
          ENDIF
          IF(OK4) THEN
           ZNUM = ZNUM + ZCADR4/DIST4
           ZDEN = ZDEN + 1./DIST4
           INUM = INUM + 1
          ENDIF
          !WRITE(*,*) OK1,OK2,OK3,OK4
          !WRITE(*,*) INUM
          !
          ! Interpolation par cadrant avec pondération 1/d^2
          IF (INUM.EQ.1) THEN
            ZSAVE = ZF(J)
            ZF(J) = 0.75*ZSAVE + 0.25*ZNUM/ZDEN
          ELSEIF (INUM.EQ.2) THEN
            ZSAVE = ZF(J)
            ZF(J) = 0.5*ZSAVE + 0.5*ZNUM/ZDEN
          ELSEIF (INUM.EQ.3) THEN
            ZSAVE =  ZF(J)
            ZF(J) = 0.25*ZSAVE + 0.75*ZNUM/ZDEN
          ELSEIF (INUM.EQ.4) THEN
            ZSAVE = ZF(J)
            ZF(J) = ZNUM/ZDEN
          !ELSE
          !  ZF(J) = ZF(J)
          ENDIF
		  if (INUM.gt.1) then
		    !print * ,DISTS
		    WRITE(*,*) 'AVANT: ', ZSAVE
            WRITE(*,*) 'Donnée: ',INUM,ZNUM/ZDEN
            WRITE(*,*) 'APRES :', ZF(J)
			endif
100     CONTINUE
      !		
	  ELSE	  
	    WRITE(LU,*) ' '
	    WRITE(LU,*) 'MISE A JOUR BATHY : NON'
		WRITE(LU,*) ' '
	  ENDIF	  
!
!-----------------------------------------------------------------------
!
      RETURN
      END SUBROUTINE T3D_CORFON
